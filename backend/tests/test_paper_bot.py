import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest
from pydantic import ValidationError

from app.brokers.alpaca.client import AlpacaConnectionError
from app.brokers.alpaca.paper_trading import (
    EQUITY_BREAKOUT_RISK,
    INTRADAY_STRATEGIES,
    RISK_PER_TRADE_BY_LEVEL,
    PaperBotError,
    PaperTradingBot,
    PendingExit,
    RiskState,
    WatchedPosition,
)
from app.core.config import Settings
from app.database.base import Base
from app.database.models import Order, RiskEvent, TradingSignal
from app.main import AggressionLevelRequest, PositionControlRequest
from app.services.ollama_trading_agent import OllamaAgentError, TradingDecision
from app.strategies.profit_protection import ProtectionRules


class FakePaperClient:
    def __init__(self):
        self.submitted_orders = []
        self.crypto_bar_requests = []
        self.crypto_bars = []
        self.equity_bars = []
        self.crypto_latest_trade = None
        self.crypto_latest_quote = None
        self.equity_latest_trade = None
        self.open_orders = []
        self.positions = []
        self.stop_orders = []
        self.clock_open = False
        self.time_to_close = timedelta(hours=3)
        self.bracket_orders = []
        self.canceled_brackets = []
        self.bracket_released = True
        self.stop_is_live = True

    def verify_paper_environment(self):
        return None

    def get_account_snapshot(self):
        return SimpleNamespace(
            status="ACTIVE",
            cash=100_000.0,
            equity=100_000.0,
            buying_power=200_000.0,
            last_equity=100_000.0,
            trading_blocked=False,
            account_blocked=False,
            shorting_enabled=True,
        )

    def get_initial_assets(self):
        return [{"symbol": "SPY", "tradable": True}]

    def get_crypto_assets(self):
        return []

    def get_liquid_equity_assets(self, limit=100):
        return self.get_initial_assets()[:limit]

    def get_liquid_crypto_assets(self, limit=100):
        return self.get_crypto_assets()[:limit]

    def get_positions(self):
        return list(self.positions)

    def get_open_orders(self):
        return list(self.open_orders)

    def cancel_order(self, order_id):
        self.open_orders = [
            order for order in self.open_orders if order["id"] != order_id
        ]

    def submit_equity_stop_order(self, **order):
        return self.submit_crypto_stop_limit_order(**order)

    def submit_crypto_stop_limit_order(self, **order):
        self.stop_orders.append(order)
        return {
            "id": f"stop-{len(self.stop_orders)}",
            "client_order_id": order["client_order_id"],
            "status": "new",
        }

    def get_recent_orders(self, days=7):
        return []

    def get_market_clock(self):
        return {
            "is_open": self.clock_open,
            "next_close": (datetime.now(timezone.utc) + self.time_to_close).isoformat(),
        }

    def submit_protected_market_order(self, **order):
        self.bracket_orders.append(order)
        return {
            "id": f"bracket-{len(self.bracket_orders)}",
            "client_order_id": order["client_order_id"],
            "status": "accepted",
        }

    def has_live_stop(self, order_id):
        return self.stop_is_live

    def cancel_bracket_exits(self, order_id):
        self.canceled_brackets.append(order_id)
        return self.bracket_released

    def get_crypto_historical_bars(self, symbol, timeframe="1Hour", days=30):
        self.crypto_bar_requests.append((symbol, timeframe, days))
        return {"bars": self.crypto_bars}

    def get_historical_bars(self, symbol, timeframe="5Min", days=10):
        return {"bars": self.equity_bars}

    def get_crypto_latest_trade(self, symbol):
        return self.crypto_latest_trade

    def get_crypto_latest_quote(self, symbol):
        return self.crypto_latest_quote

    def get_latest_trade(self, symbol):
        return self.equity_latest_trade

    def submit_market_order(self, **order):
        self.submitted_orders.append(order)
        return {
            "id": f"broker-market-order-{len(self.submitted_orders)}",
            "client_order_id": order["client_order_id"],
            "status": "filled",
            "symbol": order["symbol"],
            "side": order["side"],
            "quantity": order["quantity"],
        }


def create_test_bot(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'paper_bot.db'}"
    setup_engine = create_engine(database_url)
    Base.metadata.create_all(setup_engine)
    setup_engine.dispose()
    settings = Settings(
        ALPACA_API_KEY="PKTEST",
        ALPACA_SECRET_KEY="SKTEST",
        APCA_API_BASE_URL="https://paper-api.alpaca.markets",
        TRADING_MODE="paper",
        DATABASE_URL=database_url,
        TELEGRAM_BOT_TOKEN="",
        EQUITY_ENTRIES_ENABLED=False,
        CRYPTO_ENTRIES_ENABLED=False,
    )
    return PaperTradingBot(settings, FakePaperClient())


def test_bot_starts_paused_and_stays_paused_after_manual_pause(tmp_path):
    bot = create_test_bot(tmp_path)

    async def run():
        assert bot.status()["status"] == "paused"
        started = await bot.start()
        assert started["armed"] is True
        with pytest.raises(PaperBotError, match="Pausa el bot"):
            await bot.set_aggression_level(4)
        paused = await bot.pause()
        assert paused["armed"] is False

    asyncio.run(run())
    bot.close()


def test_emergency_stop_persists_until_explicit_reset(tmp_path):
    bot = create_test_bot(tmp_path)

    async def run():
        stopped = await bot.emergency_stop()
        assert stopped["emergency_stop"] is True
        with pytest.raises(PaperBotError, match="Kill switch activo"):
            await bot.start()
        reset = await bot.reset_emergency_stop()
        assert reset["emergency_stop"] is False
        assert reset["armed"] is False

    asyncio.run(run())
    bot.close()


def test_filled_broker_order_is_reconciled_to_neon(tmp_path):
    bot = create_test_bot(tmp_path)
    bar_timestamp = datetime.now(timezone.utc)
    registered = bot._register_order(
        client_order_id="paper-order-test-1",
        symbol="SPY",
        side="long",
        quantity=1,
        entry=100,
        stop=95,
        target=110,
        bar_timestamp=bar_timestamp,
        rationale="Test signal",
    )

    bot._reconcile_orders(
        [
            {
                "id": "broker-order-test-1",
                "client_order_id": "paper-order-test-1",
                "symbol": "SPY",
                "status": "filled",
            }
        ]
    )

    assert registered is True
    with Session(bot._engine) as session:
        order = session.query(Order).filter_by(client_order_id="paper-order-test-1").one()
        signal = session.get(TradingSignal, order.signal_id)
        assert order.status == "filled"
        assert order.broker_order_id == "broker-order-test-1"
        assert signal.status == "filled"
    latest_order = bot.status()["last_order"]
    assert latest_order["symbol"] == "SPY"
    assert latest_order["status"] == "filled"
    bot.close()


def test_risk_levels_are_persisted_and_only_change_trade_risk(tmp_path):
    bot = create_test_bot(tmp_path)

    async def run():
        for level, risk_limit in RISK_PER_TRADE_BY_LEVEL.items():
            status = await bot.set_aggression_level(level)
            assert status["aggression_level"] == level
            assert status["risk_per_trade"] == risk_limit
            state = bot._control_state(100_000, datetime.now(timezone.utc).date())
            bot._configure_risk_manager(state.aggression_level)
            assert bot._risk_manager.config.max_risk_per_trade == risk_limit
            assert bot._risk_manager.config.max_daily_loss == 0.01
            assert bot._risk_manager.config.max_weekly_loss == 0.02
        with pytest.raises(ValueError, match="entre 1 y 6"):
            await bot.set_aggression_level(7)

    asyncio.run(run())
    bot.close()


def test_aggression_request_accepts_level_six_and_rejects_higher_levels():
    assert AggressionLevelRequest(aggression_level=6).aggression_level == 6
    with pytest.raises(ValidationError):
        AggressionLevelRequest(aggression_level=7)


def test_position_control_modes_persist_and_change_only_while_paused(tmp_path):
    bot = create_test_bot(tmp_path)

    async def run():
        assert bot.status()["position_control_mode"] == "normal"
        assert bot.status()["max_open_positions"] == 5

        thirty = await bot.set_position_control_mode("thirty")
        assert thirty["position_control_mode"] == "thirty"
        assert thirty["max_open_positions"] == 30

        bot._position_control_mode = "normal"
        assert bot._position_limit(
            normal_limit=5,
            open_count=4,
            candidate_count=12,
        ) == 5
        bot._position_control_mode = "thirty"
        assert bot._position_limit(
            normal_limit=5,
            open_count=29,
            candidate_count=12,
        ) == 30

        autonomous = await bot.set_position_control_mode("autonomous")
        assert autonomous["position_control_mode"] == "autonomous"
        assert autonomous["max_open_positions"] == 5
        bot._position_control_mode = "autonomous"
        assert bot._position_limit(
            normal_limit=5,
            open_count=8,
            candidate_count=4,
        ) == 12
        assert bot._position_limit(
            normal_limit=5,
            open_count=29,
            candidate_count=4,
        ) == 30

        persisted_bot = PaperTradingBot(bot._settings, FakePaperClient())
        assert persisted_bot.status()["position_control_mode"] == "autonomous"
        bot._armed.set()
        with pytest.raises(PaperBotError, match="Pausa el bot"):
            await bot.set_position_control_mode("thirty")
        bot._armed.clear()
        persisted_bot.close()

    asyncio.run(run())
    bot.close()


def test_position_control_request_rejects_unknown_mode():
    with pytest.raises(ValidationError):
        PositionControlRequest(mode="unlimited")


def test_strategy_comparison_runs_each_enabled_strategy_in_parallel(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._active_symbols = ("AAPL",)
    bot._active_crypto_symbols = ("BTC/USD",)
    bot._client.clock_open = True
    bot._settings.crypto_entries_enabled = True
    bot._settings.equity_breakout_enabled = True
    bot._persist_strategy_comparison(True)
    bot._armed.set()
    mocker.patch.object(bot, "_manage_open_positions")
    mocker.patch.object(bot, "_manage_comparison_positions")
    intraday = mocker.patch.object(bot, "_process_intraday_entries", return_value=0)
    breakouts = mocker.patch.object(bot, "_process_equity_breakouts", return_value=0)
    crypto = mocker.patch.object(bot, "_process_crypto_symbol")

    bot._run_cycle()

    assert {call.kwargs["strategy_key"] for call in intraday.call_args_list} == {
        "long_short",
        "candles",
        "protected",
    }
    assert {call.kwargs["exit_profile"] for call in breakouts.call_args_list} == {
        "trend",
        "test1",
        "test2",
    }
    assert crypto.call_args.kwargs["allow_shared_symbols"] is True
    bot.close()


def test_comparison_registers_same_symbol_as_separate_strategy_signals(tmp_path):
    bot = create_test_bot(tmp_path)
    bar_time = datetime.now(timezone.utc)
    for strategy_key, order_id in (("trend", "trend-order"), ("test1", "test1-order")):
        assert bot._register_order(
            client_order_id=order_id,
            symbol="AAPL",
            side="long",
            quantity=1,
            entry=100,
            stop=99,
            target=101,
            bar_timestamp=bar_time,
            rationale="test signal",
            strategy_key=strategy_key,
        )

    with Session(bot._engine) as session:
        signals = session.query(TradingSignal).order_by(TradingSignal.id).all()
        assert [(signal.symbol, signal.strategy_key) for signal in signals] == [
            ("AAPL", "trend"),
            ("AAPL", "test1"),
        ]
    bot.close()


def test_comparison_metrics_attribute_realized_profit_to_strategy(tmp_path):
    bot = create_test_bot(tmp_path)
    bar_time = datetime.now(timezone.utc)
    for strategy_key, direction, exit_price in (
        ("trend", "long", 110),
        ("long_short", "short", 90),
    ):
        client_order_id = f"{strategy_key}-entry"
        bot._register_order(
            client_order_id=client_order_id,
            symbol="AAPL",
            side=direction,
            quantity=2,
            entry=100,
            stop=95 if direction == "long" else 105,
            target=None,
            bar_timestamp=bar_time,
            rationale="comparison test",
            order_type="crypto_market",
            strategy_key=strategy_key,
        )
        with Session(bot._engine) as session:
            entry = session.query(Order).filter_by(client_order_id=client_order_id).one()
            entry.status = "filled"
            entry.filled_quantity = Decimal("2")
            entry.filled_avg_price = Decimal("100")
            session.add(
                Order(
                    trading_account_id=bot._trading_account_id,
                    signal_id=entry.signal_id,
                    client_order_id=f"{strategy_key}-exit",
                    symbol="AAPL",
                    side="sell" if direction == "long" else "buy",
                    order_type="crypto_market_exit",
                    status="filled",
                    quantity=Decimal("2"),
                    filled_quantity=Decimal("2"),
                    filled_avg_price=Decimal(str(exit_price)),
                    submitted_at=bar_time,
                )
            )
            session.commit()

    performance = {
        item["strategy_key"]: item for item in bot._strategy_performance()
    }
    assert performance["trend"]["realized_pl"] == pytest.approx(20)
    assert performance["long_short"]["realized_pl"] == pytest.approx(20)
    assert performance["trend"]["winning_trades"] == 1
    assert performance["long_short"]["winning_trades"] == 1
    bot.close()


def hourly_bars(now: datetime, count: int = 220):
    last_start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
    first_start = last_start - timedelta(hours=count - 1)
    return [
        {
            "timestamp": (first_start + timedelta(hours=index)).isoformat(),
            "open": 73.5,
            "high": 74.0,
            "low": 73.0,
            "close": 73.5,
            "volume": 1000.0,
        }
        for index in range(count)
    ]


def test_crypto_entry_uses_fractional_quantity_and_paper_market_order(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    client = bot._client
    now = datetime.now(timezone.utc)
    client.crypto_bars = hourly_bars(now)
    client.crypto_latest_trade = {"price": 73.55, "timestamp": now.isoformat()}
    bot._crypto_asset_specs = {
        "BTC/USD": {
            "min_trade_increment": 0.0001,
            "min_order_size": 0.0001,
        }
    }
    bot._armed.set()
    mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_crypto_trend_signal",
        return_value={
            "direction": "long",
            "reason": "Señal alcista de prueba.",
            "entry_price": 73.5,
            "stop_loss": 70.5,
            "take_profit": None,
        },
    )

    bot._process_crypto_symbol(
        "BTC/USD",
        account=client.get_account_snapshot(),
        positions=[],
        open_orders=[],
        risk_state=RiskState(0, 100_000, False, 5),
        now=now,
    )

    submitted = client.submitted_orders[0]
    assert submitted["crypto"] is True
    assert submitted["side"] == "buy"
    assert 0 < submitted["quantity"] % 1 < 1
    assert submitted["quantity"] >= 0.0001
    with Session(bot._engine) as session:
        order = session.query(Order).filter_by(symbol="BTC/USD").one()
        assert order.order_type == "crypto_market"
        assert float(order.quantity) == pytest.approx(submitted["quantity"])
    bot.close()


def test_crypto_entry_uses_fresh_quote_when_latest_trade_is_stale(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    client = bot._client
    now = datetime.now(timezone.utc)
    client.crypto_bars = hourly_bars(now)
    client.crypto_latest_trade = {
        "price": 70.0,
        "timestamp": (now - timedelta(minutes=5)).isoformat(),
    }
    client.crypto_latest_quote = {
        "bid_price": 73.50,
        "ask_price": 73.60,
        "timestamp": now.isoformat(),
    }
    bot._crypto_asset_specs = {
        "BTC/USD": {
            "min_trade_increment": 0.0001,
            "min_order_size": 0.0001,
        }
    }
    bot._armed.set()
    mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_crypto_trend_signal",
        return_value={
            "direction": "long",
            "reason": "Señal alcista de prueba.",
            "entry_price": 73.5,
            "stop_loss": 70.5,
            "take_profit": None,
        },
    )

    bot._process_crypto_symbol(
        "BTC/USD",
        account=client.get_account_snapshot(),
        positions=[],
        open_orders=[],
        risk_state=RiskState(0, 100_000, False, 5),
        now=now,
    )

    assert len(client.submitted_orders) == 1
    assert client.submitted_orders[0]["side"] == "buy"
    bot.close()


def test_crypto_entry_rejects_wide_fallback_quote(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    client = bot._client
    now = datetime.now(timezone.utc)
    client.crypto_latest_trade = {
        "price": 70.0,
        "timestamp": (now - timedelta(minutes=5)).isoformat(),
    }
    client.crypto_latest_quote = {
        "bid_price": 70.0,
        "ask_price": 71.0,
        "timestamp": now.isoformat(),
    }
    bot._crypto_asset_specs = {"BTC/USD": {}}
    bot._armed.set()
    load_signal = mocker.patch.object(
        bot,
        "_load_crypto_signal",
        return_value=(
            {
                "direction": "long",
                "reason": "Señal alcista de prueba.",
                "entry_price": 73.5,
                "stop_loss": 70.5,
            },
            now - timedelta(hours=4),
        ),
    )

    bot._process_crypto_symbol(
        "BTC/USD",
        account=client.get_account_snapshot(),
        positions=[],
        open_orders=[],
        risk_state=RiskState(0, 100_000, False, 5),
        now=now,
    )

    assert client.submitted_orders == []
    assert "spread cripto" in bot.status()["last_decision"]
    load_signal.assert_called_once()
    bot.close()


def test_crypto_cycle_runs_only_when_enabled(tmp_path):
    bot = create_test_bot(tmp_path)
    bot._settings.crypto_entries_enabled = False
    bot._active_crypto_symbols = ("BTC/USD",)
    bot._armed.set()

    bot._run_cycle()
    assert bot._client.crypto_bar_requests == []

    bot._settings.crypto_entries_enabled = True
    bot._run_cycle()

    assert bot._client.get_market_clock()["is_open"] is False
    assert bot._client.crypto_bar_requests == [("BTC/USD", "1Hour", 90)]
    bot.close()


def test_bot_adopts_and_closes_the_confirmed_spy_test_position(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    client = bot._client
    now = datetime.now(timezone.utc)
    last_bar_start = now.replace(second=0, microsecond=0) - timedelta(minutes=5)
    first_bar_start = last_bar_start - timedelta(minutes=5 * 219)
    client.equity_bars = [
        {
            "timestamp": (first_bar_start + timedelta(minutes=5 * index)).isoformat(),
            "open": 727.0,
            "high": 728.0,
            "low": 726.0,
            "close": 727.5,
            "volume": 1000.0,
        }
        for index in range(220)
    ]
    client.equity_latest_trade = {
        "price": 725.0,
        "timestamp": now.isoformat(),
    }
    bot._armed.set()
    mocker.patch(
        "app.brokers.alpaca.paper_trading.calculate_indicators",
        return_value={"data_sufficient": True, "indicators": {"atr_14": 1.0}},
    )
    mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_trend_momentum_signal",
        return_value={"direction": "none"},
    )

    bot._manage_open_positions(
        positions=[
            {
                "symbol": "SPY",
                "quantity": 0.001360622,
                "side": "long",
                "average_entry_price": 727.608,
                "market_value": 0.99,
            }
        ],
        open_orders=[],
        broker_orders=[
            {
                "symbol": "SPY",
                "status": "filled",
                "client_order_id": "paper-test-1usd-spy-testid",
            }
        ],
        market_open=True,
        now=now,
    )

    assert len(client.submitted_orders) == 1
    assert client.submitted_orders[0]["symbol"] == "SPY"
    assert client.submitted_orders[0]["side"] == "sell"
    assert client.submitted_orders[0]["quantity"] == pytest.approx(0.001360622)
    assert bot.status()["managed_positions"] == []
    assert bot.status()["last_order"]["status"] == "filled"
    bot.close()


def test_crypto_position_is_closed_locally_when_stop_is_hit(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._active_crypto_symbols = ("BTC/USD",)
    client = bot._client
    now = datetime.now(timezone.utc)
    client.crypto_bars = hourly_bars(now)
    client.crypto_latest_trade = {
        "price": 70.0,
        "timestamp": now.isoformat(),
    }
    bot._armed.set()
    mocker.patch(
        "app.brokers.alpaca.paper_trading.calculate_indicators",
        return_value={"data_sufficient": True, "indicators": {}},
    )
    mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_trend_momentum_signal",
        return_value={"direction": "none"},
    )
    with Session(bot._engine) as session:
        signal = TradingSignal(
            trading_account_id=bot._trading_account_id,
            symbol="BTC/USD",
            direction="long",
            status="managed_position",
            rationale="Paper crypto test position.",
            entry_price=Decimal("73.55"),
            stop_loss=Decimal("70.55"),
            take_profit=Decimal("78.05"),
            data_timestamp=now,
        )
        session.add(signal)
        session.commit()

    bot._manage_open_positions(
        positions=[
            {
                "symbol": "BTC/USD",
                "quantity": 0.1,
                "side": "long",
                "average_entry_price": 73.55,
                "market_value": 7.0,
            }
        ],
        open_orders=[],
        broker_orders=[],
        market_open=False,
        now=now,
    )

    assert len(client.submitted_orders) == 1
    assert client.submitted_orders[0]["crypto"] is True
    assert client.submitted_orders[0]["side"] == "sell"
    with Session(bot._engine) as session:
        order = session.query(Order).filter_by(symbol="BTC/USD").one()
        managed_signal = session.get(TradingSignal, order.signal_id)
        assert order.order_type == "crypto_market_exit"
        assert order.status == "filled"
        assert managed_signal.status == "closed"
    bot.close()


def add_signal(bot, status="managed_position", symbol="BTC/USD"):
    with Session(bot._engine) as session:
        signal = TradingSignal(
            trading_account_id=bot._trading_account_id,
            symbol=symbol,
            direction="long",
            status=status,
            rationale="Test",
            entry_price=Decimal("100"),
            stop_loss=Decimal("95"),
        )
        session.add(signal)
        session.commit()
        return signal.id


def add_order(bot, signal_id, order_type, status, age=timedelta(0)):
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        assert signal is not None
        entry_side = "buy" if signal.direction == "long" else "sell"
        side = (
            "sell" if entry_side == "buy" else "buy"
        ) if order_type in {"crypto_market_exit", "crypto_stop_limit"} else entry_side
        order = Order(
            trading_account_id=bot._trading_account_id,
            signal_id=signal_id,
            client_order_id=f"{order_type}-{status}-{signal_id}",
            symbol="BTC/USD",
            side=side,
            order_type=order_type,
            status=status,
            quantity=Decimal("1"),
            submitted_at=datetime.now(timezone.utc) - age,
        )
        session.add(order)
        session.commit()
        return order.client_order_id


def signal_status(bot, signal_id):
    with Session(bot._engine) as session:
        return session.get(TradingSignal, signal_id).status


def manage(bot, now):
    bot._manage_open_positions(
        positions=bot._client.get_positions(),
        open_orders=bot._client.get_open_orders(),
        broker_orders=[],
        market_open=False,
        now=now,
    )


@pytest.fixture
def held_btc(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._active_crypto_symbols = ("BTC/USD",)
    bot._crypto_asset_specs = {
        "BTC/USD": {
            "min_trade_increment": 0.000000001,
            "min_order_size": 0.00002,
            "price_increment": 0.01,
        }
    }
    now = datetime.now(timezone.utc)
    bot._client.crypto_bars = hourly_bars(now)
    bot._client.crypto_latest_trade = {"price": 102.0, "timestamp": now.isoformat()}
    bot._client.positions = [
        {
            "symbol": "BTC/USD",
            "quantity": 0.5,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 51.0,
        }
    ]
    bot._armed.set()
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    signal = mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_crypto_trend_signal",
        return_value={"direction": "none"},
    )
    yield bot, add_signal(bot), signal, now
    bot.close()


def test_crypto_position_gets_one_stop_at_the_broker(held_btc):
    bot, signal_id, _, now = held_btc
    manage(bot, now)

    stop = bot._client.stop_orders[0]
    assert stop["quantity"] == 0.5
    assert stop["stop_price"] == 95.0
    assert stop["limit_price"] == pytest.approx(93.1)
    bot._client.open_orders = [
        {
            "id": "stop-1",
            "client_order_id": stop["client_order_id"],
            "symbol": "BTC/USD",
            "status": "new",
        }
    ]
    manage(bot, now)

    assert len(bot._client.stop_orders) == 1
    assert bot._client.submitted_orders == []
    assert signal_status(bot, signal_id) == "managed_position"


def test_trend_reversal_cancels_the_broker_stop_before_selling(held_btc):
    bot, signal_id, signal, now = held_btc
    signal.return_value = {"direction": "exit"}
    bot._client.open_orders = [
        {
            "id": "stop-1",
            "client_order_id": "pb-stop-btc",
            "symbol": "BTC/USD",
            "status": "new",
        }
    ]
    manage(bot, now)

    assert bot._client.open_orders == []
    assert bot._client.submitted_orders[0]["side"] == "sell"
    assert signal_status(bot, signal_id) == "closed"


def test_exit_waits_while_the_broker_stop_is_still_open(held_btc, mocker):
    bot, signal_id, signal, now = held_btc
    signal.return_value = {"direction": "exit"}
    bot._client.open_orders = [
        {
            "id": "stop-1",
            "client_order_id": "pb-stop-btc",
            "symbol": "BTC/USD",
            "status": "pending_cancel",
        }
    ]
    mocker.patch.object(bot._client, "cancel_order")
    manage(bot, now)

    assert bot._client.submitted_orders == []
    assert signal_status(bot, signal_id) == "managed_position"


def test_local_watch_continues_when_the_broker_rejects_the_stop(held_btc, mocker):
    bot, signal_id, _, now = held_btc
    mocker.patch.object(
        bot._client,
        "submit_crypto_stop_limit_order",
        side_effect=AlpacaConnectionError("rechazado"),
    )
    manage(bot, now)

    assert bot._armed.is_set()
    assert signal_status(bot, signal_id) == "managed_position"


def test_reconciliation_does_not_undo_the_state_of_a_managed_position(tmp_path):
    bot = create_test_bot(tmp_path)
    signal_id = add_signal(bot)
    entry_id = add_order(bot, signal_id, "crypto_market", "filled")
    bot._reconcile_orders(
        [{"id": "b1", "client_order_id": entry_id, "status": "filled"}]
    )
    assert signal_status(bot, signal_id) == "managed_position"

    stop_id = add_order(bot, signal_id, "crypto_stop_limit", "new", timedelta(days=20))
    bot._reconcile_orders(
        [{"id": "b2", "client_order_id": stop_id, "status": "filled"}]
    )
    assert signal_status(bot, signal_id) == "closed"
    bot.close()


def test_exit_that_never_reached_the_broker_is_retried(tmp_path):
    bot = create_test_bot(tmp_path)
    signal_id = add_signal(bot, "exit_pending")
    add_order(
        bot, signal_id, "crypto_market_exit", "submission_unknown", timedelta(hours=1)
    )
    bot._reconcile_orders([])

    assert signal_status(bot, signal_id) == "managed_position"
    bot.close()


def test_daily_limit_counts_only_entries(tmp_path):
    bot = create_test_bot(tmp_path)
    signal_id = add_signal(bot)
    add_order(bot, signal_id, "crypto_market", "filled")
    add_order(bot, signal_id, "crypto_market", "rejected")
    add_order(bot, signal_id, "crypto_market_exit", "filled")
    add_order(bot, signal_id, "crypto_stop_limit", "new")
    # Mediodía evita que la prueba dependa de la hora en que se ejecuta.
    with Session(bot._engine) as session:
        noon = datetime.now(timezone.utc).replace(hour=12)
        for order in session.query(Order):
            order.submitted_at = noon
        session.commit()
        assert bot._orders_today(session, noon) == 1
    bot.close()


def test_connection_errors_pause_only_after_repeated_failures(tmp_path):
    bot = create_test_bot(tmp_path)
    bot._armed.set()
    for _ in range(2):
        bot._handle_cycle_error(AlpacaConnectionError("sin red"))
        assert bot._armed.is_set()
    bot._handle_cycle_error(AlpacaConnectionError("sin red"))
    assert not bot._armed.is_set()

    bot._armed.set()
    bot._consecutive_failures = 0
    bot._handle_cycle_error(PaperBotError("orden sin confirmar"))
    assert not bot._armed.is_set()
    bot.close()


def test_equity_entries_are_disabled_by_default(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._active_symbols = ("SPY",)
    bot._armed.set()
    bot._client.clock_open = True
    process = mocker.patch.object(bot, "_process_symbol")
    bot._run_cycle()
    process.assert_not_called()

    bot._settings.equity_entries_enabled = True
    bot._run_cycle()
    process.assert_called_once()
    bot.close()


BREAKOUT_SIGNAL = {
    "direction": "long",
    "reason": "Ruptura de prueba.",
    "entry_price": 100.0,
    "stop_loss": 94.0,
    "take_profit": None,
}


@pytest.fixture
def breakout_bot(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    now = datetime.now(timezone.utc)
    bot._client.clock_open = True
    bot._client.equity_latest_trade = {"price": 101.0, "timestamp": now.isoformat()}
    bot._active_symbols = ("AAPL", "AMD", "AMZN", "GOOGL", "META", "MSFT")
    bot._armed.set()
    # AMD es la ruptura más fuerte y AAPL la más débil.
    strength = {"AMD": 6, "MSFT": 5, "META": 4, "AMZN": 3, "GOOGL": 2, "AAPL": 1}
    load = mocker.patch.object(
        bot,
        "_load_breakout_signal",
        side_effect=lambda symbol, now: (
            {**BREAKOUT_SIGNAL, "strength": 1 + strength[symbol] / 1000},
            now - timedelta(minutes=5),
        ),
    )
    yield bot, load
    bot.close()


def test_breakouts_buy_the_five_strongest_with_twenty_percent_each(breakout_bot):
    bot, _ = breakout_bot
    bot._run_cycle()

    orders = bot._client.submitted_orders
    assert [order["symbol"] for order in orders] == [
        "AMD",
        "MSFT",
        "META",
        "AMZN",
        "GOOGL",
    ]
    assert all(order["side"] == "buy" for order in orders)
    assert sum(order["quantity"] * 101 for order in orders) <= 100_000
    assert orders[0]["quantity"] == int(20_000 / 101)
    with Session(bot._engine) as session:
        signal = session.query(TradingSignal).filter_by(symbol="AMD").one()
        assert float(signal.stop_loss) == 95.0
        assert signal.take_profit is None


def test_test1_breakout_orders_use_one_percent_target_and_stop(breakout_bot):
    bot, _ = breakout_bot
    bot._active_symbols = ("AAPL",)

    bought = bot._process_equity_breakouts(
        account=bot._client.get_account_snapshot(),
        positions=[],
        open_orders=[],
        risk_state=RiskState(0.0, 100_000.0, False, 5),
        now=datetime.now(timezone.utc),
        exit_profile="test1",
    )

    assert bought == 1
    assert bot._client.submitted_orders == []
    assert bot._client.bracket_orders[0]["stop_loss"] == 99.99
    assert bot._client.bracket_orders[0]["take_profit"] == 102.01
    with Session(bot._engine) as session:
        signal = session.query(TradingSignal).filter_by(symbol="AAPL").one()
        signal.status = "managed_position"
        assert float(signal.stop_loss) == 99.99
        assert float(signal.take_profit) == 102.01
        assert signal.rationale.endswith("[exit_profile:test1]")
        session.commit()
        assert signal.id == bot._active_signal(
            "AAPL",
            include_filled=True,
        )["id"]
    assert bot._active_signal("AAPL", include_filled=True)["broker_bracket"] is True


@pytest.mark.parametrize("reason", ["disabled", "stale", "closed"])
def test_breakouts_do_not_buy_outside_their_conditions(breakout_bot, reason):
    bot, load = breakout_bot
    if reason == "disabled":
        bot._settings.equity_breakout_enabled = False
    elif reason == "stale":
        load.side_effect = lambda symbol, now: (
            {**BREAKOUT_SIGNAL, "strength": 1.01},
            now - timedelta(minutes=30),
        )
    else:
        bot._client.clock_open = False
    bot._run_cycle()

    assert bot._client.submitted_orders == []


def test_breakout_is_protected_at_the_broker_and_sold_on_exit(breakout_bot, mocker):
    bot, load = breakout_bot
    bot._active_symbols = ("AAPL",)
    bot._run_cycle()
    bot._client.positions = [
        {
            "symbol": "AAPL",
            "quantity": 198.0,
            "side": "long",
            "average_entry_price": 101.0,
            "market_value": 19_998.0,
        }
    ]
    entry = bot._client.submitted_orders[0]
    mocker.patch.object(
        bot._client,
        "get_recent_orders",
        return_value=[
            {
                "id": "broker-market-order-1",
                "client_order_id": entry["client_order_id"],
                "symbol": "AAPL",
                "status": "filled",
            }
        ],
    )
    bot._run_cycle()

    assert bot._client.stop_orders[0]["stop_price"] == 95.0
    assert bot._client.stop_orders[0]["quantity"] == 198
    assert len(bot._client.submitted_orders) == 1

    bot._client.open_orders = [
        {
            "id": "stop-1",
            "client_order_id": bot._client.stop_orders[0]["client_order_id"],
            "symbol": "AAPL",
            "status": "new",
        }
    ]
    load.side_effect = lambda symbol, now: ({"direction": "exit"}, now)
    bot._run_cycle()

    assert bot._client.open_orders == []
    assert bot._client.submitted_orders[1]["side"] == "sell"
    assert bot._client.submitted_orders[1]["quantity"] == 198


def test_breakout_positions_do_not_use_the_crypto_limits(breakout_bot, mocker):
    bot, _ = breakout_bot
    bot._settings.equity_breakout_enabled = False
    bot._settings.crypto_entries_enabled = True
    bot._active_crypto_symbols = ("BTC/USD",)
    add_signal(bot, symbol="AAPL")
    with Session(bot._engine) as session:
        session.query(TradingSignal).one().rationale = "Ruptura de 5 minutos: prueba"
        session.commit()
    bot._client.positions = [
        {
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 60_000.0,
        }
    ]
    crypto = mocker.patch.object(bot, "_process_crypto_symbol")
    bot._run_cycle()

    assert crypto.call_args.kwargs["positions"] == []


def test_stop_follows_a_stock_split():
    signal = {"entry_price": 1000.0, "stop_loss": 900.0}

    adjusted = PaperTradingBot._adjust_stop_for_split(
        signal, {"average_entry_price": 100.0}
    )

    assert adjusted["stop_loss"] == pytest.approx(90.0)
    assert (
        PaperTradingBot._adjust_stop_for_split(
            signal, {"average_entry_price": 1001.0}
        )
        == signal
    )


def test_sixth_breakout_waits_for_a_free_slot(breakout_bot):
    bot, load = breakout_bot
    for symbol in ("AMD", "MSFT", "META", "AMZN", "GOOGL"):
        signal_id = add_signal(bot, symbol=symbol)
        with Session(bot._engine) as session:
            signal = session.get(TradingSignal, signal_id)
            signal.rationale = "Ruptura de 5 minutos: prueba"
            session.commit()
    positions = [
        {"symbol": symbol, "market_value": 0.0}
        for symbol in ("AMD", "MSFT", "META", "AMZN", "GOOGL")
    ]

    bought = bot._process_equity_breakouts(
        account=bot._client.get_account_snapshot(),
        positions=positions,
        open_orders=[],
        risk_state=RiskState(0.0, 100_000.0, False, 5),
        now=datetime.now(timezone.utc),
    )

    assert bought == 0
    load.assert_not_called()


def test_thirty_position_mode_can_open_after_the_normal_five_slots(breakout_bot):
    bot, _ = breakout_bot
    held_symbols = ("AMD", "MSFT", "META", "AMZN", "GOOGL")
    for symbol in held_symbols:
        signal_id = add_signal(bot, symbol=symbol)
        with Session(bot._engine) as session:
            signal = session.get(TradingSignal, signal_id)
            signal.rationale = "Ruptura de 5 minutos: prueba"
            session.commit()
    positions = [
        {"symbol": symbol, "market_value": 1_000.0}
        for symbol in held_symbols
    ]

    bot._armed.clear()
    asyncio.run(bot.set_position_control_mode("thirty"))
    bot._armed.set()
    bought = bot._process_equity_breakouts(
        account=bot._client.get_account_snapshot(),
        positions=positions,
        open_orders=[],
        risk_state=RiskState(0.0, 100_000.0, False, 5),
        now=datetime.now(timezone.utc),
    )

    assert bought == 1
    assert bot._client.submitted_orders[0]["symbol"] == "AAPL"
    risk_config = bot._risk_config_for_position_limit(EQUITY_BREAKOUT_RISK, 30)
    assert risk_config.max_open_positions == 30
    assert risk_config.max_asset_exposure == pytest.approx(1 / 30)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [((14, 35, 10), 300), ((14, 35, 9), 1), ((14, 37, 10), 180)],
)
def test_cycles_follow_the_candle_close(moment, expected):
    now = datetime(2026, 12, 23, *moment, tzinfo=timezone.utc)
    assert PaperTradingBot._seconds_until_next_cycle(now) == expected


def test_activity_lists_orders_and_decisions_from_newest(breakout_bot):
    bot, _ = breakout_bot
    bot._active_symbols = ("AAPL",)
    bot._run_cycle()
    bot._log_decision(symbol="AAPL", decision="blocked", reason="Límite de prueba.")
    with Session(bot._engine) as session:
        event = session.query(RiskEvent).filter_by(decision="blocked").one()
        event.created_at = datetime.now(timezone.utc) + timedelta(minutes=1)
        session.commit()

    activity = bot.activity()

    assert [item["kind"] for item in activity] == ["blocked", "buy"]
    assert activity[0]["text"] == "Límite de prueba."


IMPULSE = {
    "long": {
        "direction": "long",
        "reason": "Sube.",
        "entry_price": 100.0,
        "stop_loss": 99.0,
        "take_profit": 102.0,
        "strength": 1.5,
        "close": 100.0,
        "day_average": 99.5,
    },
    "short": {
        "direction": "short",
        "reason": "Baja.",
        "entry_price": 100.0,
        "stop_loss": 101.0,
        "take_profit": 98.0,
        "strength": 1.2,
        "close": 100.0,
        "day_average": 100.5,
    },
}


@pytest.fixture
def intraday_bot(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    now = datetime.now(timezone.utc)
    asyncio.run(bot.set_mode("long_short"))
    bot._client.clock_open = True
    bot._client.equity_latest_trade = {"price": 101.0, "timestamp": now.isoformat()}
    bot._active_symbols = ("AAPL", "TSLA")
    bot._shortable_symbols = frozenset({"TSLA"})
    bot._armed.set()
    # La señal nació hace un instante, para que la fecha de Nueva York coincida.
    signals = {"AAPL": IMPULSE["long"], "TSLA": IMPULSE["short"]}
    mocker.patch.object(
        bot,
        "_load_intraday_signal",
        side_effect=lambda strategy, symbol, moment: (
            signals[symbol],
            datetime.now(timezone.utc) - timedelta(minutes=5),
        ),
    )
    yield bot, signals
    bot.close()


def nasdaq_moves(bot, mocker, direction, minutes_late=0):
    """La última vela de QQQ es la misma que la de las señales de prueba."""
    bar_time = datetime.now(timezone.utc) - timedelta(minutes=5)
    mocker.patch.object(
        bot,
        "_load_intraday_signal",
        side_effect=lambda strategy, symbol, moment: (
            IMPULSE["long" if symbol == "AAPL" else "short"],
            bar_time,
        ),
    )
    close = {"long": 101.0, "short": 99.0, "none": 100.0}[direction]
    latest = bar_time - timedelta(minutes=minutes_late)
    mocker.patch(
        "app.brokers.alpaca.paper_trading.completed_intraday_bars",
        return_value=[
            {"timestamp": (latest - timedelta(minutes=5)).isoformat(), "close": 100.0},
            {"timestamp": latest.isoformat(), "close": close},
        ],
    )


def hold_short(bot, mocker):
    entry = bot._client.bracket_orders[-1]
    index = len(bot._client.bracket_orders)
    bot._client.positions = [
        {
            "symbol": "TSLA",
            "quantity": -float(entry["quantity"]),
            "side": "short",
            "average_entry_price": 101.0,
            "market_value": -101.0 * entry["quantity"],
        }
    ]
    # Así se ven en Alpaca el stop y el objetivo mientras la posición vive.
    bot._client.open_orders = [
        {"id": "leg-1", "client_order_id": "a1b2", "symbol": "TSLA", "status": "new"}
    ]
    mocker.patch.object(
        bot._client,
        "get_recent_orders",
        return_value=[
            {
                "id": f"bracket-{index}",
                "client_order_id": entry["client_order_id"],
                "symbol": "TSLA",
                "status": "filled",
            }
        ],
    )
    return entry


def test_mode_persists_and_only_changes_while_paused(tmp_path):
    bot = create_test_bot(tmp_path)
    assert bot.status()["mode"] == "trend"
    assert asyncio.run(bot.set_mode("long_short"))["mode"] == "long_short"

    other = PaperTradingBot(bot._settings, FakePaperClient())
    assert other.status()["mode"] == "long_short"
    other.close()

    with pytest.raises(ValueError):
        asyncio.run(bot.set_mode("futures"))
    bot._armed.set()
    with pytest.raises(PaperBotError):
        asyncio.run(bot.set_mode("trend"))
    bot.close()


def test_test_mode_applies_profile_to_existing_managed_breakout_positions(tmp_path):
    bot = create_test_bot(tmp_path)
    bot._client.positions = [
        {
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 1_000.0,
        }
    ]
    signal_id = add_signal(bot, symbol="AAPL")
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        signal.rationale = "Ruptura de 5 minutos: test fixture"
        session.commit()

    result = asyncio.run(bot.set_mode("test1"))

    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        assert signal.rationale.endswith("[exit_profile:test1]")
        assert float(signal.stop_loss) == 99.0
        assert float(signal.take_profit) == 101.0
    assert result["mode"] == "test1"
    assert "Aplicado a 1 posiciones" in result["last_decision"]
    bot.close()


@pytest.mark.parametrize(
    ("profile", "price", "reason"),
    [
        ("test1", 101.01, "test_take_profit"),
        ("test1", 98.99, "test_stop_loss"),
    ],
)
def test_test1_closes_at_its_profit_target_or_loss_limit(
    tmp_path,
    profile,
    price,
    reason,
):
    bot = create_test_bot(tmp_path)
    bot._armed.set()
    now = datetime.now(timezone.utc)
    signal_id = add_signal(bot, status="managed_position", symbol="AAPL")
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        signal.rationale = f"Ruptura de 5 minutos: fixture [exit_profile:{profile}]"
        signal.entry_price = Decimal("100")
        signal.stop_loss = Decimal("99")
        signal.take_profit = Decimal("101")
        session.commit()
    bot._client.equity_latest_trade = {
        "price": price,
        "timestamp": now.isoformat(),
    }

    signal = bot._active_signal("AAPL", include_filled=True)
    bot._manage_strategy_position(
        position={
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": price * 10,
        },
        signal=signal,
        protective_orders=[],
        now=now,
    )

    assert bot._client.submitted_orders[0]["side"] == "sell"
    assert reason in bot.status()["last_decision"]
    bot.close()


def test_enabled_ai_blocks_entry_when_local_agent_is_unavailable(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._settings.paper_ai_agent_enabled = True
    mocker.patch.object(
        bot._ai_agent,
        "review_entry",
        side_effect=OllamaAgentError("Ollama offline"),
    )

    approved = bot._ai_approve_entry(
        symbol="AAPL",
        strategy="equity_breakout",
        direction="long",
        signal_reason="Ruptura técnica confirmada.",
        entry=100.0,
        stop=95.0,
        target=None,
        risk={
            "allowed": True,
            "notional": 1_000.0,
            "quantity": 10,
            "reason": "Validada",
        },
    )

    assert approved is False
    assert "Ollama offline" in bot.status()["last_decision"]
    bot.close()


def test_ai_early_exit_cancels_broker_bracket_before_selling(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._settings.paper_ai_agent_enabled = True
    bot._armed.set()
    now = datetime.now(timezone.utc)
    signal_id = add_signal(bot, status="managed_position", symbol="AAPL")
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        signal.rationale = "Ruptura [exit_profile:test1]"
        signal.entry_price = Decimal("100")
        signal.stop_loss = Decimal("99")
        signal.take_profit = Decimal("101")
        session.add(
            Order(
                trading_account_id=bot._trading_account_id,
                signal_id=signal_id,
                client_order_id="bracket-entry",
                broker_order_id="bracket-1",
                symbol="AAPL",
                side="buy",
                order_type="equity_test1_bracket",
                status="filled",
                quantity=Decimal("10"),
                submitted_at=now,
            )
        )
        session.commit()
    assert bot._active_signal("AAPL", include_filled=False)["broker_bracket"] is True
    bot._client.positions = [
        {
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "market_value": 1_000.0,
        }
    ]
    bot._client.equity_latest_trade = {
        "price": 100.2,
        "timestamp": now.isoformat(),
    }
    review_position = mocker.patch.object(
        bot._ai_agent,
        "review_position",
        return_value=TradingDecision(
            action="sell",
            reason="Señal deteriorada",
            confidence=0.9,
        ),
    )

    bot._manage_open_positions(
        positions=bot._client.get_positions(),
        open_orders=[],
        broker_orders=[],
        market_open=True,
        now=now,
    )

    review_position.assert_called_once()
    assert bot._client.canceled_brackets == ["bracket-1"]
    assert bot._client.submitted_orders[0]["side"] == "sell"
    assert "ai_early_exit" in bot.status()["last_decision"]
    bot.close()


def test_deterministic_test_stop_precedes_ai_review(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._settings.paper_ai_agent_enabled = True
    bot._armed.set()
    now = datetime.now(timezone.utc)
    signal_id = add_signal(bot, status="managed_position", symbol="AAPL")
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        signal.rationale = "Ruptura [exit_profile:test2]"
        signal.entry_price = Decimal("100")
        signal.stop_loss = Decimal("99")
        signal.take_profit = None
        session.commit()
    bot._client.equity_latest_trade = {
        "price": 98.0,
        "timestamp": now.isoformat(),
    }
    bot._watched["AAPL"] = WatchedPosition(now)
    review_position = mocker.patch.object(
        bot._ai_agent,
        "review_position",
        side_effect=AssertionError("hard stop must not wait for Ollama"),
    )

    bot._manage_strategy_position(
        position={
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 980.0,
        },
        signal=bot._active_signal("AAPL", include_filled=True),
        protective_orders=[],
        now=now,
    )

    review_position.assert_not_called()
    assert "test_stop_loss" in bot.status()["last_decision"]
    bot.close()


def test_test2_moves_the_broker_stop_after_one_percent_profit(tmp_path):
    bot = create_test_bot(tmp_path)
    bot._armed.set()
    now = datetime.now(timezone.utc)
    signal_id = add_signal(bot, status="managed_position", symbol="AAPL")
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        signal.rationale = "Ruptura de 5 minutos: fixture [exit_profile:test2]"
        signal.entry_price = Decimal("100")
        signal.stop_loss = Decimal("99")
        session.commit()
    bot._watched["AAPL"] = WatchedPosition(now, best_result=15.0)
    bot._client.equity_latest_trade = {
        "price": 101.2,
        "timestamp": now.isoformat(),
    }

    bot._manage_strategy_position(
        position={
            "symbol": "AAPL",
            "quantity": 10.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 1_012.0,
        },
        signal=bot._active_signal("AAPL", include_filled=True),
        protective_orders=[],
        now=now,
    )

    assert bot._client.stop_orders[-1]["stop_price"] == 100.99
    with Session(bot._engine) as session:
        signal = session.get(TradingSignal, signal_id)
        assert float(signal.stop_loss) == 100.99
        assert signal.take_profit is None
    bot.close()


def test_intraday_mode_bets_on_both_sides_with_stop_and_target(intraday_bot, mocker):
    bot, _ = intraday_bot
    breakouts = mocker.patch.object(bot, "_process_equity_breakouts")
    bot._run_cycle()

    long, short = bot._client.bracket_orders
    assert (long["symbol"], long["side"]) == ("AAPL", "long")
    assert (long["stop_loss"], long["take_profit"]) == (100.0, 103.0)
    assert (short["symbol"], short["side"]) == ("TSLA", "short")
    assert (short["stop_loss"], short["take_profit"]) == (102.0, 99.0)
    assert long["quantity"] == short["quantity"] == int(20_000 / 101)
    breakouts.assert_not_called()


@pytest.mark.parametrize("reason", ["not_shortable", "near_close", "trend_mode"])
def test_shorts_need_their_conditions(intraday_bot, mocker, reason):
    bot, _ = intraday_bot
    bot._active_symbols = ("TSLA",)
    if reason == "not_shortable":
        bot._shortable_symbols = frozenset()
    elif reason == "near_close":
        bot._client.time_to_close = timedelta(minutes=40)
    else:
        bot._persist_mode("trend")
        mocker.patch.object(bot, "_process_equity_breakouts", return_value=0)
    bot._run_cycle()

    assert bot._client.bracket_orders == []


def test_short_stays_open_until_the_price_crosses_the_day_average(intraday_bot, mocker):
    bot, signals = intraday_bot
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    entry = hold_short(bot, mocker)
    # La vela siguiente a la de entrada.
    with Session(bot._engine) as session:
        session.query(TradingSignal).one().data_timestamp -= timedelta(seconds=30)
        session.commit()

    bot._run_cycle()
    assert bot._client.submitted_orders == []

    signals["TSLA"] = {**IMPULSE["short"], "close": 101.0}
    bot._client.bracket_released = False
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    bot._run_cycle()
    assert bot._client.submitted_orders == []

    bot._client.bracket_released = True
    bot._run_cycle()
    order = bot._client.submitted_orders[0]
    assert (order["side"], order["quantity"]) == ("buy", entry["quantity"])
    assert bot._client.canceled_brackets[-1] == "bracket-1"


@pytest.mark.parametrize("armed", [True, False])
def test_manual_close_buys_back_a_short_without_leaving_its_stop(
    intraday_bot, mocker, armed
):
    bot, _ = intraday_bot
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    entry = hold_short(bot, mocker)
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    mocker.patch("app.brokers.alpaca.paper_trading.INITIAL_SYMBOLS", {"TSLA"})
    if not armed:
        bot._armed.clear()

    results = bot.close_positions(["TSLA"])

    assert results[0]["ok"] is True
    order = bot._client.submitted_orders[0]
    assert (order["side"], order["quantity"]) == ("buy", entry["quantity"])
    assert bot._client.canceled_brackets
    assert bot._client.open_orders == []
    with Session(bot._engine) as session:
        assert session.query(TradingSignal).one().status == "closed"


@pytest.mark.parametrize("reason", ["market_closed", "stop_not_released"])
def test_manual_close_does_not_sell_when_it_is_not_safe(intraday_bot, mocker, reason):
    bot, _ = intraday_bot
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    hold_short(bot, mocker)
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    mocker.patch("app.brokers.alpaca.paper_trading.INITIAL_SYMBOLS", {"TSLA"})
    if reason == "market_closed":
        bot._client.clock_open = False
    else:
        bot._client.bracket_released = False

    results = bot.close_positions(["TSLA"])

    assert results[0]["ok"] is False
    assert bot._client.submitted_orders == []
    # Con el mercado cerrado el stop no se toca.
    assert bool(bot._client.canceled_brackets) is (reason == "stop_not_released")


def test_closing_all_continues_after_one_failure(intraday_bot, mocker):
    bot, _ = intraday_bot
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    bot._client.positions = [
        {
            "symbol": symbol,
            "quantity": 3.0,
            "side": "long",
            "average_entry_price": 100.0,
            "market_value": 300.0,
        }
        for symbol in ("AAPL", "ZZZZ", "MSFT")
    ]
    submit_market_order = bot._client.submit_market_order

    def submit_or_fail(**order):
        if order["symbol"] == "ZZZZ":
            raise AlpacaConnectionError("orden rechazada")
        return submit_market_order(**order)

    mocker.patch.object(
        bot._client,
        "submit_market_order",
        side_effect=submit_or_fail,
    )

    results = bot.close_positions(["AAPL", "ZZZZ", "MSFT", "AMD", "AAPL"])

    assert [(item["symbol"], item["ok"]) for item in results] == [
        ("AAPL", True),
        ("ZZZZ", False),
        ("MSFT", True),
        ("AMD", True),
    ]
    assert [
        (order["symbol"], order["side"]) for order in bot._client.submitted_orders
    ] == [("AAPL", "sell"), ("MSFT", "sell")]


def test_manual_close_can_close_a_held_stock_outside_the_bot_universe(
    tmp_path,
    mocker,
):
    bot = create_test_bot(tmp_path)
    bot._client.clock_open = True
    bot._client.positions = [
        {
            "symbol": "NFLX",
            "quantity": 50.0,
            "side": "long",
            "average_entry_price": 65.69,
            "market_value": 3_284.5,
        }
    ]
    bot._all_equity_symbols = frozenset({"SPY"})
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")

    result = bot.close_positions(["NFLX"])[0]

    assert result["ok"] is True
    assert "orden de cierre enviada" in result["message"]
    assert bot._client.submitted_orders[0]["symbol"] == "NFLX"
    assert bot._client.submitted_orders[0]["side"] == "sell"
    assert bot._client.submitted_orders[0]["quantity"] == 50.0
    bot.close()


def test_each_trade_is_announced_once_with_its_real_result(intraday_bot, mocker):
    bot, _ = intraday_bot
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    mocker.patch.object(Settings, "has_telegram_credentials", return_value=True)
    messages = []
    mocker.patch.object(bot, "_notify", side_effect=messages.append)
    bot._active_symbols = ("TSLA",)
    now = datetime.now(timezone.utc)
    fills = [
        {
            "symbol": "TSLA",
            "side": "sell",
            "quantity": 10.0,
            "price": 101.0,
            "filled_at": moment.isoformat(),
            "client_order_id": identifier,
            "order_type": "market",
        }
        for moment, identifier in (
            (now - timedelta(days=1), "pb-tsla-202612221620-s-1898bfdb0477"),
        )
    ]
    bot._client.get_filled_orders = lambda days: list(fills)
    mocker.patch.object(bot._client, "get_positions", return_value=[])
    account = bot._client.get_account_snapshot()
    account.equity = 100_050.0
    mocker.patch.object(bot._client, "get_account_snapshot", return_value=account)

    bot._run_exclusive_cycle()
    assert messages == []

    entry = bot._client.bracket_orders[0]
    fills.append(
        {
            **fills[0],
            "quantity": float(entry["quantity"]),
            "filled_at": datetime.now(timezone.utc).isoformat(),
            "client_order_id": entry["client_order_id"],
        }
    )
    bot._run_exclusive_cycle()
    bot._run_exclusive_cycle()
    assert len(messages) == 1
    assert "apuesto a que baja" in messages[0]
    assert "🛑 Si sube a $102.00" in messages[0]
    assert "Hoy vamos ganando $50.00" in messages[0]

    # El objetivo se ejecuta en Alpaca, sin una orden del bot.
    fills.append(
        {
            **fills[1],
            "side": "buy",
            "price": 99.0,
            "filled_at": datetime.now(timezone.utc).isoformat(),
            "client_order_id": "64d62909-d720-472f-bd3b-39b0ebec83bc",
            "order_type": "limit",
        }
    )
    bot._run_exclusive_cycle()
    assert len(messages) == 2
    assert "¡Ganamos" in messages[1]
    assert "Llegó al objetivo" in messages[1]


def test_a_failed_notice_does_not_stop_the_bot(intraday_bot, mocker):
    bot, _ = intraday_bot
    mocker.patch.object(Settings, "has_telegram_credentials", return_value=True)
    bot._client.get_filled_orders = mocker.Mock(side_effect=AlpacaConnectionError("x"))
    bot._announce_trades()


def test_full_slots_are_not_reported_as_missing_signals(intraday_bot):
    bot, _ = intraday_bot
    strategy = INTRADAY_STRATEGIES["candles"]
    positions = [
        {"symbol": f"S{index}"} for index in range(strategy.risk.max_open_positions)
    ]

    opened = bot._process_intraday_entries(
        strategy,
        account=bot._client.get_account_snapshot(),
        positions=positions,
        open_orders=[],
        risk_state=RiskState(0.0, 100_000.0, False, 5),
        now=datetime.now(timezone.utc),
    )

    assert opened == 0
    assert bot.status()["last_decision"].startswith("Cupos llenos: 5 de 5")


@pytest.mark.parametrize("reason", ["near_close", "left_from_yesterday"])
@pytest.mark.parametrize("mode", ["long_short", "candles", "protected"])
def test_intraday_positions_do_not_sleep_open(intraday_bot, mocker, reason, mode):
    bot, _ = intraday_bot
    nasdaq_moves(bot, mocker, "short")
    bot._persist_mode(mode)
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    hold_short(bot, mocker)
    if reason == "near_close":
        bot._client.time_to_close = timedelta(minutes=5)
    else:
        with Session(bot._engine) as session:
            session.query(TradingSignal).one().data_timestamp -= timedelta(days=1)
            session.commit()
    # También se cierra si después se eligió el otro modo.
    bot._persist_mode("trend")
    mocker.patch.object(bot, "_process_equity_breakouts", return_value=0)
    bot._run_cycle()

    assert bot._client.submitted_orders[0]["side"] == "buy"


@pytest.mark.parametrize("direction", ["long", "short", "none"])
def test_candles_only_open_with_the_nasdaq(intraday_bot, mocker, direction):
    bot, _ = intraday_bot
    bot._persist_mode("candles")
    nasdaq_moves(bot, mocker, direction)
    bot._run_cycle()

    opened = [order["side"] for order in bot._client.bracket_orders]
    assert opened == ([] if direction == "none" else [direction])
    if direction == "none":
        assert "Nasdaq" in bot.status()["last_decision"]


def test_candles_do_not_open_with_an_older_nasdaq_candle(intraday_bot, mocker):
    bot, _ = intraday_bot
    bot._persist_mode("candles")
    nasdaq_moves(bot, mocker, "long", minutes_late=5)
    bot._run_cycle()
    assert bot._client.bracket_orders == []


def test_candle_positions_ignore_the_day_average(intraday_bot, mocker):
    bot, signals = intraday_bot
    nasdaq_moves(bot, mocker, "short")
    bot._persist_mode("candles")
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    hold_short(bot, mocker)
    with Session(bot._engine) as session:
        signal = session.query(TradingSignal).one()
        assert signal.rationale.startswith("Velas de 5 minutos:")
        signal.data_timestamp -= timedelta(seconds=30)
        session.commit()
    signals["TSLA"] = {**IMPULSE["short"], "close": 101.0}
    bot._run_cycle()

    assert bot._client.submitted_orders == []
    assert bot._client.canceled_brackets == []


@pytest.fixture
def protected_short(intraday_bot, mocker):
    """Un corto abierto en el modo Protegido, con las órdenes a mercado simuladas."""
    bot, _ = intraday_bot
    nasdaq_moves(bot, mocker, "short")
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    bot._persist_mode("protected")
    bot._active_symbols = ("TSLA",)
    bot._shortable_symbols = frozenset({"TSLA", "AMD"})
    bot._run_exclusive_cycle()
    hold_short(bot, mocker)

    def close_position(**order):
        bot._client.positions = []
        bot._client.open_orders = []
        return {"id": "exit-1", "status": "filled", **order}

    submit = mocker.patch.object(
        bot._client, "submit_market_order", side_effect=close_position
    )

    def goes(result):
        bot._client.positions[0]["unrealized_pl"] = result
        bot._run_exclusive_watch()

    yield bot, goes, submit


def exit_reasons(bot):
    with Session(bot._engine) as session:
        return [
            event.reason
            for event in session.query(RiskEvent).filter_by(event_type="paper_bot_exit")
        ]


def test_protected_entry_risks_the_maximum_loss(protected_short):
    bot, _, _ = protected_short
    entry = bot._client.bracket_orders[0]
    loss = (entry["stop_loss"] - 101.0) * entry["quantity"]
    assert loss == pytest.approx(100, abs=1)


def test_protected_position_is_sold_when_it_gives_back_a_fifth(protected_short):
    bot, goes, submit = protected_short
    # Otra acción da señal, pero hasta ahora no había motivo para revisarla.
    bot._active_symbols = ("AMD", "TSLA")
    goes(90.0)
    goes(120.0)
    goes(97.0)
    submit.assert_not_called()

    goes(96.0)
    assert submit.call_args.kwargs["side"] == "buy"
    assert exit_reasons(bot) == ["profit_protected"]
    # El cupo libre se usa sin esperar la próxima vela, y no repite la señal vieja.
    assert [order["symbol"] for order in bot._client.bracket_orders] == ["TSLA", "AMD"]


def test_protected_position_looks_for_a_replacement_after_its_stop(protected_short):
    bot, goes, submit = protected_short
    bot._active_symbols = ("AMD", "TSLA")
    goes(-50.0)
    bot._client.positions = []
    # Alpaca tarda en cancelar el objetivo: se vuelve a intentar.
    bot._run_exclusive_watch()
    assert len(bot._client.bracket_orders) == 1

    bot._client.open_orders = []
    bot._run_exclusive_watch()
    submit.assert_not_called()
    assert [order["symbol"] for order in bot._client.bracket_orders] == ["TSLA", "AMD"]


def test_protected_position_leaves_after_losing_for_an_hour(protected_short):
    bot, goes, submit = protected_short
    bot._watched["TSLA"].opened_at -= timedelta(minutes=59)
    goes(-20.0)
    submit.assert_not_called()
    bot._watched["TSLA"].opened_at -= timedelta(minutes=2)
    goes(20.0)
    submit.assert_not_called()
    goes(-20.0)
    assert exit_reasons(bot) == ["losing_too_long"]


def test_a_decided_exit_is_finished_even_if_the_price_recovers(protected_short):
    bot, goes, submit = protected_short
    goes(100.0)
    bot._client.bracket_released = False
    goes(80.0)
    submit.assert_not_called()
    bot._client.bracket_released = True
    goes(130.0)
    submit.assert_called_once()


def test_best_result_is_recovered_from_the_candles_after_a_restart(
    protected_short, mocker
):
    bot, _, submit = protected_short
    bot._watched = {}
    now = datetime.now(timezone.utc)
    mocker.patch(
        "app.brokers.alpaca.paper_trading.completed_intraday_bars",
        return_value=[
            # La primera es anterior a la operación.
            {"timestamp": (now - timedelta(hours=1)).isoformat(), "low": 90.0},
            {"timestamp": (now + timedelta(seconds=1)).isoformat(), "low": 100.0},
        ],
    )
    # Llegó a ganar unos $198, así que con $150 ya devolvió más de 20%.
    bot._client.positions[0]["unrealized_pl"] = 150.0
    bot._run_exclusive_cycle()
    submit.assert_called_once()


def test_other_modes_are_not_watched_between_candles(intraday_bot, mocker):
    bot, _ = intraday_bot
    nasdaq_moves(bot, mocker, "short")
    bot._persist_mode("candles")
    bot._active_symbols = ("TSLA",)
    bot._run_cycle()
    hold_short(bot, mocker)
    bot._run_cycle()
    assert bot._watched == {}


def test_protected_positions_are_checked_between_candles(protected_short, mocker):
    bot, _, _ = protected_short
    mocker.patch("app.brokers.alpaca.paper_trading.WATCH_INTERVAL_SECONDS", 0.02)
    mocker.patch.object(bot, "_seconds_until_next_cycle", return_value=0.3)
    watch = mocker.patch.object(
        bot,
        "_run_exclusive_watch",
        # Un corte breve no detiene la vigilancia ni pausa el bot.
        side_effect=[AlpacaConnectionError("corte"), *[None] * 50],
    )
    asyncio.run(bot._wait_for_next_cycle())
    assert watch.call_count > 1
    assert bot._armed.is_set()


def test_protection_numbers_persist_and_only_change_while_paused(tmp_path):
    bot = create_test_bot(tmp_path)
    assert bot.status()["protection"]["max_loss"] == 100
    rules = ProtectionRules(max_loss=400, protect_from=300, give_back_percent=70)
    asyncio.run(bot.set_protection_rules(rules))
    # Elegir otro modo no borra los números.
    asyncio.run(bot.set_mode("protected"))
    asyncio.run(bot.set_mode("trend"))
    assert bot._protection_rules() == rules

    bot._armed.set()
    with pytest.raises(PaperBotError):
        asyncio.run(bot.set_protection_rules(ProtectionRules()))
    bot.close()


def test_bot_state_and_orders_are_isolated_by_trading_account(tmp_path):
    first = create_test_bot(tmp_path)
    second = PaperTradingBot(
        first._settings,
        FakePaperClient(),
        trading_account_id=2,
    )
    bar_timestamp = datetime.now(timezone.utc)
    first_order_id = first._client_order_id("SPY", "long", bar_timestamp)
    second_order_id = second._client_order_id("SPY", "long", bar_timestamp)

    async def configure_bots():
        await first.set_mode("candles")
        await first.set_aggression_level(2)
        await first.emergency_stop()
        await second.set_mode("long_short")

    asyncio.run(configure_bots())
    assert first._register_order(
        client_order_id=first_order_id,
        symbol="SPY",
        side="long",
        quantity=1,
        entry=100,
        stop=95,
        target=110,
        bar_timestamp=bar_timestamp,
        rationale="first account",
    )
    assert second._register_order(
        client_order_id=second_order_id,
        symbol="SPY",
        side="long",
        quantity=1,
        entry=100,
        stop=95,
        target=110,
        bar_timestamp=bar_timestamp,
        rationale="second account",
    )

    first_status = first.status()
    second_status = second.status()
    assert first_status["mode"] == "candles"
    assert first_status["aggression_level"] == 2
    assert first_status["emergency_stop"] is True
    assert first_status["last_order"]["client_order_id"] == first_order_id
    assert second_status["mode"] == "long_short"
    assert second_status["aggression_level"] == 5
    assert second_status["emergency_stop"] is False
    assert second_status["last_order"]["client_order_id"] == second_order_id

    first.close()
    second.close()


def test_protection_numbers_and_notices_are_isolated_by_trading_account(tmp_path):
    first = create_test_bot(tmp_path)
    second = PaperTradingBot(
        first._settings, FakePaperClient(), trading_account_id=2
    )
    asyncio.run(first.set_protection_rules(ProtectionRules(max_loss=400)))
    asyncio.run(second.set_protection_rules(ProtectionRules(max_loss=50)))
    assert first.status()["protection"]["max_loss"] == 400
    assert second.status()["protection"]["max_loss"] == 50

    bar_time = datetime.now(timezone.utc)
    order_id = first._client_order_id("SPY", "long", bar_time)
    first._register_order(
        client_order_id=order_id,
        symbol="SPY",
        side="long",
        quantity=1,
        entry=100,
        stop=95,
        target=110,
        bar_timestamp=bar_time,
        rationale="Velas de 5 minutos: Martillo.",
    )
    fill = {"client_order_id": order_id, "symbol": "SPY"}
    assert first._trade_context(fill)["signal"]["stop_loss"] == 95
    assert second._trade_context(fill)["signal"] is None
    first.close()
    second.close()


@pytest.fixture
def candle_short(intraday_bot, mocker):
    """Un corto abierto en el modo Velas."""
    bot, _ = intraday_bot
    nasdaq_moves(bot, mocker, "short")
    mocker.patch("app.brokers.alpaca.paper_trading.time_module.sleep")
    bot._persist_mode("candles")
    bot._active_symbols = ("TSLA",)
    bot._shortable_symbols = frozenset({"TSLA", "AMD"})
    bot._run_cycle()
    hold_short(bot, mocker)
    yield bot


def test_session_end_is_retried_until_alpaca_releases_the_shares(candle_short, mocker):
    bot = candle_short
    notify = mocker.patch.object(bot, "_notify")
    bot._client.time_to_close = timedelta(minutes=5)
    bot._client.bracket_released = False
    bot._run_exclusive_cycle()
    assert bot._needs_watch()
    notify.assert_not_called()

    for _ in range(3):
        bot._run_exclusive_watch()
    assert bot._client.submitted_orders == []
    # Un solo aviso, no uno cada 15 segundos.
    assert "TSLA" in notify.call_args.args[0]
    notify.assert_called_once()

    bot._client.clock_open = False
    for _ in range(2):
        bot._run_exclusive_watch()
    assert notify.call_count == 2
    assert "El mercado cerró" in notify.call_args.args[0]
    bot._client.clock_open = True

    bot._client.bracket_released = True
    bot._run_exclusive_watch()
    assert bot._client.submitted_orders[0]["side"] == "buy"
    assert exit_reasons(bot) == ["session_end"]

    bot._client.positions = []
    bot._run_exclusive_watch()
    assert not bot._needs_watch()


def test_exits_between_candles_do_not_open_candle_trades(candle_short):
    bot = candle_short
    bot._active_symbols = ("AMD", "TSLA")
    bot._pending_exits["TSLA"] = PendingExit("session_end")
    bot._run_exclusive_watch()
    assert len(bot._client.submitted_orders) == 1
    assert len(bot._client.bracket_orders) == 1


def test_position_without_stop_is_closed(candle_short):
    bot = candle_short
    bot._run_cycle()
    assert bot._client.submitted_orders == []
    bot._client.stop_is_live = False
    bot._run_cycle()
    assert exit_reasons(bot) == ["stop_missing"]


def test_a_connection_error_does_not_leave_other_positions_open(tmp_path, mocker):
    bot = create_test_bot(tmp_path)
    bot._armed.set()
    positions = [
        {"symbol": symbol, "quantity": -1.0, "side": "short"}
        for symbol in ("AAPL", "AMD", "AMZN")
    ]
    mocker.patch.object(
        bot,
        "_active_signal",
        return_value={
            "id": 1,
            "status": "managed_position",
            "direction": "short",
            "intraday_strategy": INTRADAY_STRATEGIES["candles"],
        },
    )
    manage = mocker.patch.object(
        bot,
        "_manage_intraday_position",
        side_effect=[AlpacaConnectionError("corte"), None, None],
    )
    with pytest.raises(AlpacaConnectionError):
        bot._manage_open_positions(
            positions=positions,
            open_orders=[],
            broker_orders=[],
            market_open=True,
            now=datetime.now(timezone.utc),
        )
    assert manage.call_count == 3
    bot.close()


def test_a_failed_cycle_is_repeated_without_waiting_for_the_next_candle(
    candle_short, mocker
):
    bot = candle_short
    bot._handle_cycle_error(AlpacaConnectionError("corte"))
    assert bot._needs_watch()
    cycle = mocker.patch.object(bot, "_run_cycle")
    bot._run_exclusive_watch()
    cycle.assert_called_once()
    assert not bot._needs_watch()
    assert bot.status()["last_error"] is None


def test_bot_finishes_a_manual_close_that_alpaca_delayed(candle_short, mocker):
    bot = candle_short
    mocker.patch("app.brokers.alpaca.paper_trading.INITIAL_SYMBOLS", {"TSLA"})
    bot._client.bracket_released = False
    result = bot.close_positions(["TSLA"])[0]
    assert result["ok"] is False
    assert "cada 15 segundos" in result["message"]

    bot._client.bracket_released = True
    bot._run_exclusive_watch()
    assert exit_reasons(bot) == ["manual_close"]


def test_closing_after_hours_says_if_the_stop_is_missing(candle_short, mocker):
    bot = candle_short
    mocker.patch("app.brokers.alpaca.paper_trading.INITIAL_SYMBOLS", {"TSLA"})
    bot._client.clock_open = False
    assert "conserva" in bot.close_positions(["TSLA"])[0]["message"]
    bot._client.open_orders = []
    assert "no tiene stop" in bot.close_positions(["TSLA"])[0]["message"]
