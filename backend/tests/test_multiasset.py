import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from app.brokers.alpaca.client import AlpacaConnectionError
from app.multiasset.analysis import evaluate, weighted_score
from app.multiasset.engine import MultiAssetEngine, MultiAssetError
from app.multiasset.portfolio import Portfolio
from app.multiasset.twelve_data import (
    InvalidKeyError,
    MarketDataError,
    TwelveDataClient,
)
from app.multiasset.universe import UNIVERSE, market_is_open

# Miércoles, 15:05 en Londres y 11:05 en Nueva York: todo abierto.
NOW = datetime(2026, 6, 10, 15, 5, tzinfo=timezone.utc)


def make_bars(interval, end, *, drift, price=100.0, count=260, seed=1, volume=1000.0):
    step = timedelta(hours=1) if interval == "1h" else timedelta(days=1)
    if interval == "1h":
        last = end.replace(minute=0)
    else:
        last = end.replace(hour=0, minute=0)
    noise = np.random.default_rng(seed).normal(0, 0.004, count)
    # La tendencia se acelera al final para que el MACD la confirme.
    moves = noise + drift * np.where(np.arange(count) > count - 15, 1.8, 0.8)
    closes = price * np.exp(np.cumsum(moves) - np.sum(moves))
    bars = []
    for index, close in enumerate(closes):
        start = last - step * (count - 1 - index)
        bars.append({
            "timestamp": start.isoformat(), "open": close, "high": close * 1.004,
            "low": close * 0.996, "close": float(close),
            "volume": volume * (1.5 if index >= count - 2 else 1),
        })
    return bars


class FakeTwelve:
    configured = True
    key_rejected = False

    def __init__(self, drifts, now=lambda: NOW):
        self.drifts, self.now, self.prices = drifts, now, {}

    def credits_used_today(self):
        return 0

    def time_series(self, symbol, interval, size=260):
        if symbol not in self.drifts:
            raise MarketDataError("sin datos")
        kind = UNIVERSE[symbol].kind
        return make_bars(
            interval, self.now(), drift=self.drifts[symbol],
            price=self.prices.get(symbol, 100.0), seed=sum(map(ord, symbol)),
            volume=0 if kind in {"divisa", "materia_prima"} else 1000,
        )


class FakeAlpaca:
    def __init__(self):
        self.orders, self.submitted, self.held = {}, [], []
        self.fail_submit = False
        self.account, self.fills = "CUENTA1", []
        self.cash = self.equity = 100_000.0

    def get_account_snapshot(self):
        if self.account is None:
            raise AlpacaConnectionError("sin conexión")
        return SimpleNamespace(
            account_number=self.account, cash=self.cash, equity=self.equity
        )

    def get_filled_orders(self, days):
        return self.fills

    def get_market_clock(self):
        return {"is_open": True}

    def get_latest_trade(self, symbol):
        return {"price": 100.0, "timestamp": NOW.isoformat()}

    get_crypto_latest_quote = get_latest_trade

    def get_historical_bars(self, symbol, timeframe, days):
        interval = {"1Hour": "1h", "1Day": "1day"}[timeframe]
        return {"bars": self.source.time_series(symbol, interval)}

    get_crypto_historical_bars = get_historical_bars

    def get_news(self, symbol, days):
        return []

    def get_positions(self):
        return self.held

    def get_open_orders(self):
        return []

    def submit_market_order(self, **order):
        self.submitted.append(order)
        if self.fail_submit:
            raise AlpacaConnectionError("corte")

    def get_order_by_client_id(self, order_id):
        return self.orders.get(order_id)


def engine_for(tmp_path, drifts, alpaca=None, now=lambda: NOW):
    book = Portfolio(tmp_path / "book.json", 100_000)
    # Las compras de acciones exigen que el SPY esté sobre su promedio de 200 días.
    twelve = FakeTwelve({"SPY": 0.0004, **drifts} if drifts else drifts, now)
    if alpaca:
        alpaca.source = twelve
    engine = MultiAssetEngine(book, twelve, alpaca, now=now)
    engine._data._pause = lambda seconds: None
    return engine


def decision(report, symbol):
    return next(d for d in report["decisiones"] if d["activo"] == symbol)


def test_missing_component_weight_is_redistributed():
    full = dict.fromkeys(
        ("tendencia", "momento", "volumen", "beneficio_riesgo", "contexto"), 0.8
    )
    assert weighted_score(full) == 80
    assert weighted_score({**full, "volumen": None, "contexto": None}) == 80
    assert weighted_score({**full, "tendencia": 1, "volumen": None}) == pytest.approx(87.1)


@pytest.mark.parametrize(
    ("symbol", "when", "expected"),
    [
        ("EUR/USD", datetime(2026, 6, 13, 12, tzinfo=timezone.utc), False),
        ("EUR/USD", datetime(2026, 6, 14, 22, tzinfo=timezone.utc), True),
        ("XAU/USD", datetime(2026, 6, 10, 21, 30, tzinfo=timezone.utc), False),
        ("AAPL", datetime(2026, 6, 10, 21, tzinfo=timezone.utc), False),
        ("BTC/USD", datetime(2026, 6, 13, 12, tzinfo=timezone.utc), True),
    ],
)
def test_market_hours(symbol, when, expected):
    assert market_is_open(UNIVERSE[symbol], when) is expected


def test_size_follows_formula_and_caps(tmp_path):
    book = Portfolio(tmp_path / "b.json", 100_000)
    # Riesgo: 1000 / 50 = 20 unidades de 100 USD.
    assert book.size(UNIVERSE["AAPL"], 100, 50)[0] == 20
    # Con stop cercano manda el máximo de 10% por activo.
    assert book.size(UNIVERSE["AAPL"], 100, 99)[0] == 70


def test_usd_base_pair_measures_risk_in_dollars(tmp_path):
    book = Portfolio(tmp_path / "b.json", 100_000)
    asset = UNIVERSE["USD/JPY"]
    quantity, _ = book.size(asset, 150, 120)
    assert quantity == 4000  # 4000 USD x 30 yenes / 120 = 1000 USD
    book.open("USD/JPY", quantity, 150, 120, 200, "tendencia", NOW)
    book.close("USD/JPY", 120, "stop", NOW)
    assert book.equity() == pytest.approx(99_000)


def test_group_and_cash_limits(tmp_path):
    book = Portfolio(tmp_path / "b.json", 100_000)
    book.open("BTC/USD", 100, 100, 90, 130, "tendencia", NOW)
    book.open("ETH/USD", 50, 100, 90, 130, "tendencia", NOW)
    assert book.size(UNIVERSE["SOL/USD"], 100, 99) == (0.0, "clase")
    book.data["cash"] = 3_000
    assert book.size(UNIVERSE["AAPL"], 100, 99)[1] == "efectivo"


def test_uptrend_buys_with_all_requirements(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    result = decision(engine.run_cycle(), "AAPL")
    assert result["accion"] == "COMPRAR", result
    assert result["puntuacion"] >= 60
    risk = result["cantidad"] * (result["precio_entrada"] - result["stop_loss"])
    assert risk <= 1000.01
    assert result["cantidad"] * result["precio_entrada"] <= 10_000.01
    assert "AAPL" in engine.portfolio.positions
    # Un segundo ciclo mantiene: nunca promedia.
    assert decision(engine.run_cycle(), "AAPL")["accion"] == "MANTENER"


def test_downtrend_and_reference_pair_wait(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": -0.004, "USD/COP": 0.004})
    report = engine.run_cycle()
    assert decision(report, "AAPL")["accion"] == "ESPERAR"
    assert "referencia" in decision(report, "USD/COP")["motivo"]
    assert decision(report, "MSFT")["accion"] == "ESPERAR"
    assert not engine.portfolio.positions


def test_report_matches_requested_format(tmp_path):
    report = engine_for(tmp_path, {"AAPL": 0.004}).run_cycle()
    assert set(report) == {"fecha", "decisiones", "efectivo_disponible", "alertas"}
    assert set(report["decisiones"][0]) == {
        "activo", "accion", "puntuacion", "cantidad", "precio_entrada",
        "stop_loss", "objetivo", "motivo",
    }
    json.dumps(report, allow_nan=False)


def test_analysis_without_execution_changes_nothing(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    assert decision(engine.run_cycle(False), "AAPL")["accion"] == "COMPRAR"
    assert not engine.portfolio.positions
    assert not (tmp_path / "book.json").exists()


@pytest.mark.parametrize(
    ("stop", "target", "reason"), [(101, 130, "stop"), (80, 99, "objetivo")]
)
def test_exits_at_levels(tmp_path, stop, target, reason):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    engine.portfolio.open("AAPL", 10, 100, stop, target, "tendencia", NOW)
    result = decision(engine.run_cycle(), "AAPL")
    assert result["accion"] == "VENDER"
    assert reason in result["motivo"]
    assert "AAPL" not in engine.portfolio.positions


def test_correlated_assets_are_not_accumulated(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004, "MSFT": 0.004})
    source = engine._twelve.time_series
    engine._twelve.time_series = lambda symbol, *a: source(
        "AAPL" if symbol in {"AAPL", "MSFT"} else symbol, *a
    )
    report = engine.run_cycle()
    actions = {decision(report, s)["accion"] for s in ("AAPL", "MSFT")}
    assert actions == {"COMPRAR", "ESPERAR"}


def test_daily_loss_blocks_entries_and_drawdown_halts(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    book = engine.portfolio
    book.data.update(day=NOW.date().isoformat(), cash=96_000)
    assert "diaria" in decision(engine.run_cycle(), "AAPL")["motivo"]
    assert not book.data["halted"]
    book.data["cash"] = 89_000
    engine.run_cycle()
    assert book.data["halted"]
    with pytest.raises(Exception, match="revisión humana"):
        engine.start()
    engine.resume_after_review()
    assert not book.data["halted"]


def test_uncertain_order_is_queried_never_resent(tmp_path):
    alpaca = FakeAlpaca()
    alpaca.fail_submit = True
    clock = [NOW]
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca, lambda: clock[0])
    engine.run_cycle()
    assert len(alpaca.submitted) == 1
    engine.run_cycle()
    assert len(alpaca.submitted) == 1
    # Sobrevive a un reinicio porque se guardó antes de enviarla.
    assert Portfolio(tmp_path / "book.json", 1).pending
    order_id = alpaca.submitted[0]["client_order_id"]
    alpaca.orders[order_id] = {
        "status": "filled", "filled_quantity": 5.0, "filled_price": 100.5,
    }
    engine.run_cycle()
    assert not engine.portfolio.pending
    assert engine.portfolio.positions["AAPL"]["entry"] == 100.5
    assert len(alpaca.submitted) == 1


def test_asset_held_by_another_bot_is_simulated(tmp_path):
    alpaca = FakeAlpaca()
    alpaca.held = [{"symbol": "AAPL", "quantity": -58}]
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca)
    messages = []
    engine._notify = messages.append
    assert decision(engine.run_cycle(), "AAPL")["accion"] == "COMPRAR"
    engine.portfolio.positions["AAPL"]["stop"] = 101
    engine._tick()
    assert "AAPL" not in engine.portfolio.positions
    # Ni la compra ni la venta tocan la posición del otro bot.
    assert not alpaca.submitted
    assert len(messages) == 2
    assert all("simulación interna" in message for message in messages)


def test_incomplete_history_is_rejected():
    bars = make_bars("1h", NOW, drift=0.001, count=50)
    with pytest.raises(ValueError, match="Historial incompleto"):
        evaluate(UNIVERSE["AAPL"], 100, bars, bars)


class FakeSession:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def get(self, url, **kwargs):
        self.calls.append(kwargs)
        return self

    def json(self):
        return self.payload


def test_twelve_data_limits_and_hides_key(tmp_path):
    clock, waits = [0.0], []

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds

    row = {"datetime": "2026-06-10", "open": "1", "high": "2", "low": "1", "close": "2"}
    session = FakeSession({"values": [row]})
    client = TwelveDataClient(
        "secreta", tmp_path / "u.json", session=session,
        clock=lambda: clock[0], sleep=sleep, now=lambda: NOW,
    )
    for _ in range(9):
        client.time_series("EUR/USD", "1day")
    assert waits == [61]
    assert "secreta" not in str(session.calls[0]["params"])
    (tmp_path / "u.json").write_text(
        json.dumps({"date": NOW.date().isoformat(), "credits": 800})
    )
    with pytest.raises(MarketDataError, match="800"):
        client.time_series("EUR/USD", "1day")


def test_twelve_data_error_is_reported(tmp_path):
    session = FakeSession({"status": "error", "code": 429, "message": "x"})
    client = TwelveDataClient("k", tmp_path / "u.json", session=session)
    with pytest.raises(MarketDataError, match="429"):
        client.time_series("EUR/USD", "1h")


def test_api_exposes_status_and_guards_start(
    tmp_path, monkeypatch, authenticated_api_headers
):
    from fastapi.testclient import TestClient

    import app.main as main

    engine = engine_for(tmp_path, {"AAPL": 0.004, "EUR/USD": 0.001})
    monkeypatch.setattr(main, "_multiasset", engine)
    monkeypatch.setattr(main, "_paper_bots", {})
    engine.run_cycle()
    assert TestClient(main.app).get("/api/multiasset/status").status_code == 401
    client = TestClient(main.app, headers=authenticated_api_headers)
    status = client.get("/api/multiasset/status").json()
    assert status["armed"] is False
    assert "AAPL" in {p["symbol"] for p in status["portfolio"]["positions"]}
    assert len(client.get("/api/multiasset/decisions").json()["decisiones"]) == len(UNIVERSE)
    assert client.post("/api/multiasset/start", json={}).status_code == 422
    engine._twelve.configured = False
    response = client.post(
        "/api/multiasset/start", json={"confirmation": "START_PAPER"}
    )
    assert response.status_code == 409


def test_both_bots_can_run_in_the_same_account(
    monkeypatch, authenticated_api_headers
):
    from fastapi.testclient import TestClient

    import app.main as main

    engine = SimpleNamespace(
        armed=True, start=lambda: None, status=lambda: {"armed": True}
    )
    monkeypatch.setattr(main, "_multiasset", engine)

    async def start_bot():
        return {"armed": True}

    bot = SimpleNamespace(armed=True, start=start_bot)
    monkeypatch.setattr(main, "get_paper_bot", lambda _: bot)
    monkeypatch.setattr(main, "_paper_bots", {1: bot})
    client = TestClient(main.app, headers=authenticated_api_headers)
    start = {"confirmation": "START_PAPER"}
    assert client.post("/api/bot/start", json=start).status_code == 200
    assert client.post("/api/multiasset/start", json=start).status_code == 200


def test_only_the_shared_account_hides_the_other_bot(monkeypatch):
    import app.main as main
    from app.multiasset.shared_account import SharedAccountClient

    monkeypatch.setenv("ALPACA_API_KEY", "cuenta-compartida")
    monkeypatch.setattr(main, "AlpacaPaperClient", lambda settings: "cliente")
    shared = SimpleNamespace(alpaca_api_key="cuenta-compartida")
    assert isinstance(main.own_client(shared), SharedAccountClient)
    assert main.own_client(SimpleNamespace(alpaca_api_key="otra")) == "cliente"


def test_env_file_with_bom_keeps_first_variable(tmp_path, monkeypatch):
    from app.core.config import Settings

    for name in ("ALPACA_API_KEY", "APCA_API_KEY_ID"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / ".env"
    path.write_text("ALPACA_API_KEY=clave\n", "utf-8-sig")
    assert Settings(_env_file=path).alpaca_api_key == "clave"


def test_each_operation_is_notified_with_its_data(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    messages = []
    engine._notify = messages.append
    engine.run_cycle(False)
    assert not messages
    engine.run_cycle()
    assert len(messages) == 1 and messages[0].startswith("COMPRA AAPL")
    for label in ("Cantidad", "Precio", "Stop loss", "Objetivo", "Puntuación", "Motivo"):
        assert f"{label}: " in messages[0]
    engine.portfolio.positions["AAPL"]["target"] = 90
    engine.run_cycle()
    assert messages[1].startswith("VENTA AAPL")
    assert "Resultado neto: " in messages[1]
    print("\n\n".join(messages))


def test_telegram_messages_carry_the_bot_name(monkeypatch):
    from app.services.telegram_service import TelegramService

    service, sent = TelegramService(), []

    class Response:
        def raise_for_status(self): ...

        def json(self):
            return {"ok": True}

    service.token, service.default_chat_id = "prueba", "1"
    monkeypatch.setattr(
        service.session, "post", lambda url, json, timeout: sent.append(json) or Response()
    )
    assert service.send_message("COMPRA AAPL")
    assert sent[0]["text"] == "👻 Test Money | COMPRA AAPL"


@pytest.mark.parametrize("halted", [False, True])
@pytest.mark.parametrize("symbol", ["AAPL", "EUR/USD"])
def test_stops_are_guarded_while_not_buying(tmp_path, symbol, halted):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {"AAPL": 0.004, "EUR/USD": 0.004}, alpaca)
    book = engine.portfolio
    # El precio falso es 100: el stop en 101 ya fue tocado.
    book.open(symbol, 10, 105, 101, 130, "tendencia", NOW)
    book.data["halted"] = halted
    assert not engine.armed
    engine._tick()
    assert symbol not in book.positions
    assert not book.positions, "en pausa no debe comprar"


def test_drawdown_halt_keeps_guarding(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    engine._armed.set()
    engine.portfolio.open("AAPL", 10, 100, 80, 130, "tendencia", NOW)
    engine.portfolio.data["cash"] = 85_000
    engine._tick()
    assert not engine.armed and engine.portfolio.data["halted"]
    assert "AAPL" in engine.portfolio.positions
    engine.portfolio.positions["AAPL"]["stop"] = 101
    engine._tick()
    assert "AAPL" not in engine.portfolio.positions


def test_guard_failure_does_not_spend_a_credit_each_minute(tmp_path):
    clock = [NOW]
    engine = engine_for(tmp_path, {}, now=lambda: clock[0])
    engine.portfolio.open("EUR/USD", 10, 100, 90, 130, "tendencia", NOW)
    calls = []

    def fail(*args):
        calls.append(args)
        raise MarketDataError("corte")

    engine._twelve.time_series = fail
    for _ in range(5):
        engine._tick()
        clock[0] += timedelta(minutes=1)
    assert len(calls) == 1
    engine._tick()
    assert len(calls) == 2


def test_rejected_key_stops_after_one_request(tmp_path):
    session = FakeSession({"status": "error", "code": 401, "message": "x"})
    client = TwelveDataClient(
        "k", tmp_path / "u.json", session=session, now=lambda: NOW
    )
    engine = MultiAssetEngine(
        Portfolio(tmp_path / "b.json", 100_000), client, now=lambda: NOW
    )
    messages = []
    engine._notify = messages.append
    engine._armed.set()
    engine._tick()
    engine._tick()
    assert len(session.calls) == 1
    assert client.credits_used_today() == 0
    assert not engine.armed and engine.status()["key_rejected"]
    assert "rechazó la clave" in engine.status()["last_error"]
    assert len(messages) == 1
    with pytest.raises(Exception, match="rechazó la clave"):
        engine.start()
    with pytest.raises(InvalidKeyError):
        engine.run_cycle()


def test_restart_resumes_guard_without_buying(tmp_path):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    engine.guard_open_positions()
    assert engine._thread is None
    engine.portfolio.open("AAPL", 10, 105, 101, 130, "tendencia", NOW)
    engine.guard_open_positions()
    for _ in range(100):
        if not engine.portfolio.positions:
            break
        threading.Event().wait(0.05)
    assert not engine.portfolio.positions
    assert not engine.armed


@pytest.mark.parametrize(
    ("day_macd", "hour_macd", "valid"), [(1, -1, True), (-1, 1, True), (-1, -1, False)]
)
def test_trend_accepts_macd_from_either_timeframe(monkeypatch, day_macd, hour_macd, valid):
    import app.multiasset.analysis as analysis

    real = analysis.calculate_indicators
    values = iter([hour_macd, day_macd])

    def with_macd(bars):
        result = real(bars)
        result["indicators"]["macd_histogram"] = next(values)
        return result

    monkeypatch.setattr(analysis, "calculate_indicators", with_macd)
    seed = sum(map(ord, "AAPL"))
    hourly = make_bars("1h", NOW, drift=0.004, seed=seed)
    daily = make_bars("1day", NOW, drift=0.004, seed=seed)
    result = evaluate(UNIVERSE["AAPL"], 100, hourly, daily)
    assert result.regime_1d == "tendencia_alcista"
    assert result.setup_valid is valid


def test_money_summary_adds_up_to_equity(tmp_path):
    book = Portfolio(tmp_path / "b.json", 100_000)
    book.open("BTC/USD", 50, 100, 90, 130, "tendencia", NOW)
    book.open("USD/JPY", 5000, 150, 140, 170, "tendencia", NOW)
    book.open("AAPL", 10, 100, 90, 130, "tendencia", NOW)
    book.close("AAPL", 110, "objetivo", NOW)
    book.positions["BTC/USD"]["last_price"] = 104
    book.positions["USD/JPY"]["last_price"] = 148
    money = book.summary(NOW)["money"]
    assert money["invested"] == pytest.approx(10_000)
    assert money["closed_pnl"] == pytest.approx(100)
    assert 100_000 + money["open_pnl"] + money["closed_pnl"] == pytest.approx(
        book.equity()
    )


def test_new_assets_are_accepted_only_by_this_engine():
    from app.brokers.alpaca.client import INITIAL_SYMBOLS, STOCK_SYMBOLS

    stocks = {a.symbol for a in UNIVERSE.values() if a.kind in {"accion", "etf"}}
    assert stocks <= STOCK_SYMBOLS
    assert "JPM" not in INITIAL_SYMBOLS


def add_alpaca_position(engine, symbol="AAPL"):
    engine.portfolio.open(
        symbol, 10, 100, 90, 130, "tendencia", NOW - timedelta(days=1)
    )
    engine.portfolio.positions[symbol]["on_alpaca"] = True
    engine.portfolio.save()


def test_each_account_keeps_its_own_portfolio(tmp_path):
    first = FakeAlpaca()
    first.held = [{"symbol": "AAPL", "quantity": 10}]
    engine = engine_for(tmp_path, {}, first)
    add_alpaca_position(engine)
    engine.protect()
    assert engine.status()["account"] == "CUENTA1"
    assert engine.portfolio.positions

    second = FakeAlpaca()
    second.account = "CUENTA2"
    engine = engine_for(tmp_path, {}, second)
    engine.protect()
    status = engine.status()
    assert status["account"] == "CUENTA2"
    assert status["portfolio"]["positions"] == []
    assert status["portfolio"]["equity"] == 100_000
    assert status["other_accounts"] == [{"account": "CUENTA1", "symbols": ["AAPL"]}]
    assert second.submitted == []

    engine = engine_for(tmp_path, {}, first)
    engine.protect()
    assert list(engine.portfolio.positions) == ["AAPL"]
    assert engine.status()["other_accounts"] == []


def test_portfolio_without_account_number_returns_to_its_account(tmp_path):
    add_alpaca_position(engine_for(tmp_path, {}))
    other = FakeAlpaca()
    other.account = "CUENTA2"
    engine = engine_for(tmp_path, {}, other)
    engine.protect()
    assert not engine.portfolio.positions
    assert engine.status()["other_accounts"] == [{"account": None, "symbols": ["AAPL"]}]

    owner = FakeAlpaca()
    owner.held = [{"symbol": "AAPL", "quantity": 10}]
    engine = engine_for(tmp_path, {}, owner)
    engine.protect()
    assert list(engine.portfolio.positions) == ["AAPL"]
    assert engine.status()["other_accounts"] == []


@pytest.mark.parametrize(
    ("held", "fills", "left", "exit_price"),
    [
        (0, [("sell", 110.0)], 0, 110.0),
        (0, [("buy", 500.0)], 0, 100.0),
        (4, [("sell", 110.0)], 4, 110.0),
        (9.98, [], 10, None),
    ],
)
def test_restart_matches_what_alpaca_holds(tmp_path, held, fills, left, exit_price):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {}, alpaca)
    engine.portfolio.data["account"] = "CUENTA1"
    add_alpaca_position(engine)
    alpaca.held = [{"symbol": "AAPL", "quantity": held}] if held else []
    alpaca.fills = [
        {"symbol": "AAPL", "side": side, "quantity": 5.0, "price": price,
         "filled_at": NOW.isoformat()}
        for side, price in fills
    ]
    engine.protect()
    position = engine.portfolio.positions.get("AAPL", {"quantity": 0})
    assert position["quantity"] == pytest.approx(left)
    trades = engine.portfolio.data["trades"]
    assert [trade["exit"] for trade in trades] == ([exit_price] if exit_price else [])
    assert alpaca.submitted == []


def test_nothing_is_traded_until_the_account_is_known(tmp_path):
    alpaca = FakeAlpaca()
    alpaca.account = None
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca)
    with pytest.raises(MultiAssetError, match="identificar la cuenta"):
        engine.start()
    with pytest.raises(MultiAssetError):
        engine.run_cycle()
    assert not engine.armed and alpaca.submitted == []
    assert "identificar la cuenta" in engine.status()["last_error"]
    alpaca.account = "CUENTA1"
    engine.protect()
    assert engine.status()["last_error"] is None


def test_several_strategies_are_evaluated_and_the_best_one_is_used(monkeypatch):
    from app.multiasset import analysis

    hourly = make_bars("1h", NOW, drift=0.004)
    daily = make_bars("1day", NOW, drift=0.004)
    patterns = [["martillo"]]
    monkeypatch.setattr(analysis, "detect_patterns", lambda bars: (patterns[0], []))
    high = max(bar["high"] for bar in daily[-55:])

    calm = evaluate(UNIVERSE["AAPL"], 100, hourly, daily)
    assert set(calm.signals) == {"tendencia", "velas"}
    strong = evaluate(UNIVERSE["AAPL"], high * 1.03, hourly, daily)
    assert set(strong.signals) == {"tendencia", "impulso", "ruptura", "velas"}
    assert strong.strategy in strong.signals and strong.reward_risk >= 2
    patterns[0] = []
    assert evaluate(UNIVERSE["AAPL"], 100, hourly, daily).signals == ["tendencia"]

    falling = make_bars("1day", NOW, drift=-0.004)
    patterns[0] = ["martillo"]
    result = evaluate(UNIVERSE["AAPL"], 100, hourly, falling)
    assert result.signals == [] and not result.setup_valid


@pytest.mark.parametrize(
    ("drifts", "text"),
    [({"SPY": -0.002}, "Mercado general débil"), ({}, "Sin datos de SPY")],
)
def test_weak_market_blocks_purchases(tmp_path, drifts, text):
    engine = engine_for(tmp_path, {"AAPL": 0.004, "EUR/USD": 0.004, **drifts})
    if not drifts:
        del engine._twelve.drifts["SPY"]
    report = engine.run_cycle()
    assert text in decision(report, "AAPL")["motivo"]
    assert set(engine.portfolio.positions) == {"EUR/USD"}


@pytest.mark.parametrize(
    ("days", "entry", "closed"), [(11, 101, True), (11, 99, False), (9, 101, False)]
)
def test_stale_losers_are_closed(tmp_path, days, entry, closed):
    engine = engine_for(tmp_path, {"AAPL": 0.004})
    engine.portfolio.open(
        "AAPL", 10, entry, 80, 130, "impulso", NOW - timedelta(days=days)
    )
    engine.run_cycle()
    trades = engine.portfolio.data["trades"]
    assert bool(trades) is closed
    if closed:
        assert trades[0]["reason"] == "Sigue en pérdida tras 10 días."
        row = engine.status()["portfolio"]["strategies"][0]
        assert (row["strategy"], row["trades"], row["won"]) == ("impulso", 1, 0)
        assert row["net_pnl"] == pytest.approx(trades[0]["net_pnl"])


def test_results_by_strategy_accept_old_trades(tmp_path):
    book = Portfolio(tmp_path / "book.json", 100_000)
    book.data["trades"] = [
        {"symbol": "AAPL", "net_pnl": 5.0},
        {"symbol": "AAPL", "net_pnl": -2.0, "strategy": "velas"},
        {"symbol": "AAPL", "net_pnl": 9.0, "strategy": "velas"},
    ]
    assert book.by_strategy() == [
        {"strategy": "velas", "trades": 2, "won": 1, "net_pnl": 7.0},
        {"strategy": None, "trades": 1, "won": 1, "net_pnl": 5.0},
    ]


def test_alpaca_assets_do_not_spend_twelve_data_credits(tmp_path):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {"AAPL": 0.004, "EUR/USD": 0.001}, alpaca)
    alpaca.source = FakeTwelve({"SPY": 0.0004, "AAPL": 0.004, "BTC/USD": 0.001})
    asked = []
    original = engine._twelve.time_series
    engine._twelve.time_series = lambda symbol, *a: asked.append(symbol) or original(symbol, *a)

    def broken(symbol, timeframe, days):
        raise AlpacaConnectionError("corte de Alpaca")

    alpaca.get_crypto_historical_bars = broken
    report = engine.run_cycle(False)
    assert asked and not any(UNIVERSE[symbol].on_alpaca for symbol in asked)
    assert decision(report, "AAPL")["accion"] == "COMPRAR"
    assert "corte de Alpaca" in decision(report, "BTC/USD")["motivo"]


def test_crypto_positions_are_smaller(tmp_path):
    book = Portfolio(tmp_path / "book.json", 100_000)
    assert book.size(UNIVERSE["DOGE/USD"], 100, 99)[0] == pytest.approx(35)
    assert book.size(UNIVERSE["AAPL"], 100, 99)[0] == 70


def test_crypto_quote_uses_the_midpoint():
    from app.brokers.alpaca.client import AlpacaPaperClient, normalize_symbol

    client = AlpacaPaperClient.__new__(AlpacaPaperClient)
    client.verify_paper_environment = lambda: None
    quote = SimpleNamespace(bid_price=99.0, ask_price=101.0, timestamp=NOW)
    client._crypto_data_client = SimpleNamespace(
        get_crypto_latest_quote=lambda request, feed: {"DOGE/USD": quote}
    )
    assert client.get_crypto_latest_quote("DOGE/USD") == {
        "price": 100.0, "timestamp": NOW.isoformat(),
    }
    quote.bid_price = 0
    with pytest.raises(AlpacaConnectionError):
        client.get_crypto_latest_quote("DOGE/USD")
    with pytest.raises(ValueError):
        client.get_crypto_latest_quote("PEPE/USD")
    assert normalize_symbol("DOGEUSD") == "DOGE/USD"


def alpaca_position(symbol, quantity, price=100.0):
    return {
        "symbol": symbol, "quantity": quantity, "side": "long",
        "average_entry_price": price, "market_value": quantity * price,
        "cost_basis": quantity * price, "unrealized_pl": 0.0,
        "unrealized_pl_percent": 0.0,
    }


def test_share_sets_the_capital_without_counting_as_profit(tmp_path):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca)
    engine._default_share = 0.2
    engine.protect()
    book = engine.portfolio
    assert (book.equity(), book.data["capital"], book.data["share"]) == (20_000, 20_000, 0.2)

    book.open("EUR/USD", 5000, 1.0, 0.9, 1.3, "tendencia", NOW)
    book.positions["EUR/USD"]["last_price"] = 1.1
    book.data["peak_equity"] = 25_625
    drawdown = 1 - book.equity() / book.data["peak_equity"]
    engine.set_share(0.4)
    assert book.equity() == pytest.approx(40_000)
    assert book.equity() - book.data["capital"] == pytest.approx(500)
    assert 1 - book.equity() / book.data["peak_equity"] == pytest.approx(drawdown)
    assert not book.daily_limit_reached()

    cash = book.data["cash"]
    with pytest.raises(MultiAssetError, match="invertidos"):
        engine.set_share(0.05)
    assert (book.data["cash"], book.data["share"]) == (cash, 0.4)
    engine._armed.set()
    with pytest.raises(MultiAssetError, match="Pausa"):
        engine.set_share(0.5)


def test_share_endpoint_validates_the_percentage(
    tmp_path, monkeypatch, authenticated_api_headers
):
    from fastapi.testclient import TestClient

    import app.main as main

    engine = engine_for(tmp_path, {}, FakeAlpaca())
    monkeypatch.setattr(main, "_multiasset", engine)
    client = TestClient(main.app, headers=authenticated_api_headers)
    for wrong in (0, 4.9, 101):
        response = client.post("/api/multiasset/share", json={"share_percent": wrong})
        assert response.status_code == 422
    response = client.post("/api/multiasset/share", json={"share_percent": 30})
    assert response.json()["share"] == 0.3
    assert response.json()["portfolio"]["equity"] == pytest.approx(30_000)


@pytest.mark.parametrize(("cash", "bought"), [(100_000, True), (1_000, True), (5, False)])
def test_purchases_never_exceed_the_real_cash(tmp_path, cash, bought):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca)
    alpaca.cash = cash
    report = engine.run_cycle()
    orders = [o for o in alpaca.submitted if o["symbol"] == "AAPL"]
    assert bool(orders) is bought
    if bought:
        assert sum(o["quantity"] * 100 for o in alpaca.submitted) <= cash
    else:
        assert "efectivo libre" in decision(report, "AAPL")["motivo"]


def test_short_proceeds_are_not_free_cash(tmp_path):
    alpaca = FakeAlpaca()
    engine = engine_for(tmp_path, {"AAPL": 0.004}, alpaca)
    alpaca.held = [alpaca_position("NVDA", -200)]
    alpaca.cash = 20_000
    engine.run_cycle()
    assert not alpaca.submitted


def shared_client(engine, positions, *, cash, orders=()):
    from app.brokers.alpaca.client import PaperAccountSnapshot
    from app.multiasset.shared_account import SharedAccountClient

    account = PaperAccountSnapshot(
        "CUENTA1", "ACTIVE", "USD", cash, 100_000, 200_000, 100_000,
        False, False, False, True,
    )
    raw = SimpleNamespace(
        get_positions=lambda: positions,
        get_account_snapshot=lambda: account,
        get_open_orders=lambda symbol=None: list(orders),
        get_recent_orders=lambda days: list(orders),
        get_filled_orders=lambda days: list(orders),
        verify_paper_environment=lambda: "ok",
    )
    return SharedAccountClient(raw, engine.reservation)


def test_the_other_bot_sees_only_its_part(tmp_path):
    engine = engine_for(tmp_path, {}, FakeAlpaca())
    engine._default_share = 0.2
    engine.protect()
    orders = [{"client_order_id": "ma-1"}, {"client_order_id": "pb-1"}]
    spy = alpaca_position("SPY", 300)
    client = shared_client(engine, [spy], cash=70_000, orders=orders)
    # Sin haberlo iniciado nunca, no aparta dinero.
    assert client.get_account_snapshot().cash == 70_000

    engine.portfolio.data["started_at"] = NOW.isoformat()
    add_alpaca_position(engine, "AAPL")
    engine.portfolio.pending["ma-2"] = {
        "symbol": "KO", "side": "buy", "quantity": 5, "price": 100,
    }
    positions = [spy, alpaca_position("AAPL", 10), alpaca_position("KO", 5)]
    client = shared_client(engine, positions, cash=68_500, orders=orders)
    assert [p["symbol"] for p in client.get_positions()] == ["SPY"]
    assert client.reserved_symbols() == {"AAPL", "KO"}
    snapshot = client.get_account_snapshot()
    # 20 000 del multiactivo menos 1 000 ya invertidos en AAPL.
    assert snapshot.cash == pytest.approx(68_500 - 19_000)
    assert snapshot.buying_power == pytest.approx(100_000 - 31_500 - 19_000)
    assert snapshot.equity == 100_000
    for method in (client.get_open_orders, client.get_recent_orders, client.get_filled_orders):
        assert [o["client_order_id"] for o in method()] == ["pb-1"]
    assert client.verify_paper_environment() == "ok"


def test_a_position_of_both_bots_is_split(tmp_path):
    engine = engine_for(tmp_path, {}, FakeAlpaca())
    engine.protect()
    add_alpaca_position(engine, "AAPL")
    both = shared_client(engine, [alpaca_position("AAPL", 30)], cash=0).get_positions()
    assert (both[0]["quantity"], both[0]["market_value"]) == (20, pytest.approx(2000))
    # La comisión cripto deja un poco menos de lo registrado: no es del otro bot.
    assert not shared_client(engine, [alpaca_position("AAPL", 9.97)], cash=0).get_positions()


def test_the_other_bot_waits_until_the_account_is_known(tmp_path):
    alpaca = FakeAlpaca()
    alpaca.account = None
    engine = engine_for(tmp_path, {}, alpaca)
    with pytest.raises(AlpacaConnectionError):
        engine.reservation()
    alpaca.account = "CUENTA1"
    assert engine.reservation().quantities == {}
