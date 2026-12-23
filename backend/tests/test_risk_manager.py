import pytest

from app.risk.manager import RiskConfig, RiskContext, RiskManager


def valid_context(**overrides):
    values = {
        "equity": 100_000.0,
        "buying_power": 50_000.0,
        "daily_pnl": 0.0,
        "weekly_pnl": 0.0,
        "high_watermark": 100_000.0,
        "trades_today": 0,
        "open_positions": 0,
        "asset_exposure": 0.0,
        "total_exposure": 0.0,
        "data_age_seconds": 5.0,
    }
    values.update(overrides)
    return RiskContext(**values)


def test_risk_manager_sizes_position_under_all_caps():
    decision = RiskManager().evaluate(
        symbol="spy",
        side="long",
        entry_price=100,
        stop_loss=98,
        take_profit=103,
        context=valid_context(),
    )

    assert decision["allowed"] is True
    assert decision["symbol"] == "SPY"
    assert decision["quantity"] == 100
    assert decision["risk_amount"] == 200
    assert decision["notional"] == 10_000
    assert decision["risk_reward_ratio"] == 1.5


@pytest.mark.parametrize(
    ("context_overrides", "reason_fragment"),
    [
        ({"kill_switch_active": True}, "Kill switch"),
        ({"data_age_seconds": 61}, "desactualizados"),
        ({"daily_pnl": -1_000}, "pérdida diaria"),
        ({"weekly_pnl": -2_000}, "pérdida semanal"),
        ({"high_watermark": 100_000, "equity": 94_000}, "drawdown"),
        ({"trades_today": 3}, "operaciones diarias"),
        ({"open_positions": 3}, "posiciones simultáneas"),
        ({"has_existing_position": True}, "posición abierta"),
    ],
)
def test_risk_manager_blocks_unsafe_context(context_overrides, reason_fragment):
    decision = RiskManager().evaluate(
        symbol="SPY",
        side="long",
        entry_price=100,
        stop_loss=98,
        take_profit=103,
        context=valid_context(**context_overrides),
    )

    assert decision["allowed"] is False
    assert reason_fragment in decision["reason"]
    assert decision["quantity"] == 0


def test_risk_manager_requires_a_valid_stop_and_reward_ratio():
    manager = RiskManager()
    context = valid_context()

    without_stop = manager.evaluate(
        symbol="SPY",
        side="long",
        entry_price=100,
        stop_loss=None,
        take_profit=103,
        context=context,
    )
    poor_reward = manager.evaluate(
        symbol="SPY",
        side="long",
        entry_price=100,
        stop_loss=98,
        take_profit=102,
        context=context,
    )

    assert without_stop["allowed"] is False
    assert "stop loss" in without_stop["reason"]
    assert poor_reward["allowed"] is False
    assert "riesgo/beneficio" in poor_reward["reason"]


def test_risk_budget_never_exceeds_authorized_capital():
    manager = RiskManager(RiskConfig(authorized_capital=20_000))

    decision = manager.evaluate(
        symbol="SPY",
        side="long",
        entry_price=100,
        stop_loss=98,
        take_profit=103,
        context=valid_context(equity=1_000_000, buying_power=1_000_000),
    )

    assert decision["allowed"] is True
    assert decision["authorized_equity_basis"] == 20_000
    assert decision["risk_budget"] == 50
    assert decision["risk_amount"] <= 50


def test_risk_manager_sizes_fractional_crypto_and_includes_taker_fees():
    manager = RiskManager(
        RiskConfig(
            max_asset_exposure=0.02,
            max_total_exposure=0.02,
        )
    )

    decision = manager.evaluate(
        symbol="BTC/USD",
        side="long",
        entry_price=10_000,
        stop_loss=9_000,
        take_profit=11_500,
        context=valid_context(),
        quantity_increment=0.0001,
        minimum_quantity=0.0001,
        fee_rate_per_side=0.0025,
    )

    assert decision["allowed"] is True
    assert decision["quantity"] == pytest.approx(0.2)
    assert decision["risk_amount"] == pytest.approx(209.5)
    assert decision["risk_amount"] <= decision["risk_budget"]


def test_risk_manager_blocks_fractional_order_below_asset_minimum():
    decision = RiskManager().evaluate(
        symbol="BTC/USD",
        side="long",
        entry_price=100,
        stop_loss=98,
        take_profit=103,
        context=valid_context(),
        quantity_increment=0.1,
        minimum_quantity=200,
    )

    assert decision["allowed"] is False
    assert decision["quantity"] == 0


def test_invalid_risk_configuration_is_rejected():
    with pytest.raises(ValueError, match="no puede superar"):
        RiskConfig(max_risk_per_trade=0.02, max_daily_loss=0.01)


def test_risk_manager_accepts_a_trade_without_profit_target():
    decision = RiskManager().evaluate(
        symbol="BTC/USD",
        side="long",
        entry_price=100,
        stop_loss=95,
        take_profit=None,
        context=valid_context(),
        quantity_increment=0.0001,
        minimum_quantity=0.0001,
    )

    assert decision["allowed"] is True
    assert decision["risk_reward_ratio"] is None
