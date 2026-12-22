import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
import pytest
from pydantic import ValidationError

from app.brokers.alpaca.paper_trading import (
    RISK_PER_TRADE_BY_LEVEL,
    PaperBotError,
    PaperTradingBot,
    RiskState,
)
from app.core.config import Settings
from app.database.base import Base
from app.database.models import Order, TradingSignal
from app.main import AggressionLevelRequest


class FakePaperClient:
    def __init__(self):
        self.submitted_orders = []
        self.crypto_bar_requests = []
        self.crypto_bars = []
        self.equity_bars = []
        self.crypto_latest_trade = None
        self.equity_latest_trade = None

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

    def get_positions(self):
        return []

    def get_open_orders(self):
        return []

    def get_recent_orders(self, days=7):
        return []

    def get_market_clock(self):
        return {"is_open": False}

    def get_crypto_historical_bars(self, symbol, timeframe="1Hour", days=30):
        self.crypto_bar_requests.append((symbol, timeframe, days))
        return {"bars": self.crypto_bars}

    def get_historical_bars(self, symbol, timeframe="5Min", days=10):
        return {"bars": self.equity_bars}

    def get_crypto_latest_trade(self, symbol):
        return self.crypto_latest_trade

    def get_latest_trade(self, symbol):
        return self.equity_latest_trade

    def submit_market_order(self, **order):
        self.submitted_orders.append(order)
        return {
            "id": "broker-market-order",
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
        "app.brokers.alpaca.paper_trading.calculate_indicators",
        return_value={"data_sufficient": True, "indicators": {}},
    )
    mocker.patch(
        "app.brokers.alpaca.paper_trading.generate_trend_momentum_signal",
        return_value={
            "direction": "long",
            "reason": "Señal alcista de prueba.",
            "entry_price": 73.5,
            "stop_loss": 70.5,
            "take_profit": 78.0,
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


def test_crypto_cycle_runs_when_equity_market_is_closed(tmp_path):
    bot = create_test_bot(tmp_path)
    bot._active_crypto_symbols = ("BTC/USD",)
    bot._armed.set()

    bot._run_cycle()

    assert bot._client.get_market_clock()["is_open"] is False
    assert bot._client.crypto_bar_requests == [("BTC/USD", "1Hour", 30)]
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
