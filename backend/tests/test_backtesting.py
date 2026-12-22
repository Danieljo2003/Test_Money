from datetime import datetime, timedelta, timezone

import pytest

from app.backtesting.engine import (
    BacktestConfig,
    run_trend_momentum_backtest,
    walk_forward_backtest,
)


def flat_bars(count: int):
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "timestamp": start + timedelta(days=index),
            "open": 100.0,
            "high": 102.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1000.0,
        }
        for index in range(count)
    ]


def test_backtest_enters_on_next_bar_and_uses_conservative_intrabar_exit(mocker):
    mocker.patch(
        "app.backtesting.engine.generate_trend_momentum_signal",
        return_value={
            "direction": "long",
            "stop_loss": 99.0,
            "take_profit": 101.0,
        },
    )

    result = run_trend_momentum_backtest(flat_bars(205))

    assert result["trade_count"] > 0
    first_trade = result["trades"][0]
    assert first_trade["entry_time"] > first_trade["signal_time"]
    assert first_trade["entry_price"] > 100.0
    assert first_trade["exit_reason"] == "stop_ambiguous_bar"
    assert result["same_bar_stop_target_policy"] == "stop_first_conservative"
    assert result["final_equity"] < result["initial_capital"]


def test_backtest_includes_costs_and_respects_cash_position_limit(mocker):
    mocker.patch(
        "app.backtesting.engine.generate_trend_momentum_signal",
        return_value={
            "direction": "long",
            "stop_loss": 99.0,
            "take_profit": 110.0,
        },
    )
    config = BacktestConfig(
        initial_capital=1_000,
        risk_per_trade=0.01,
        commission_per_share=0.01,
        slippage_bps=10,
    )

    result = run_trend_momentum_backtest(flat_bars(203), config)

    assert result["trade_count"] > 0
    assert all(trade["quantity"] * trade["entry_price"] <= 1_000 for trade in result["trades"])
    assert all(trade["commission"] > 0 for trade in result["trades"])
    assert result["slippage_bps_per_fill"] == 10


def test_entry_commission_is_not_deducted_twice(mocker):
    mocker.patch(
        "app.backtesting.engine.generate_trend_momentum_signal",
        return_value={
            "direction": "long",
            "stop_loss": 99.0,
            "take_profit": 101.0,
        },
    )
    config = BacktestConfig(
        initial_capital=10_000,
        risk_per_trade=0.01,
        commission_per_share=0.01,
        slippage_bps=0,
    )

    result = run_trend_momentum_backtest(flat_bars(203), config)
    trade = result["trades"][0]

    assert trade["commission"] == pytest.approx(trade["quantity"] * 0.02)
    assert result["final_equity"] == pytest.approx(
        result["initial_capital"] + sum(item["net_pnl"] for item in result["trades"]),
        abs=0.01,
    )


def test_backtest_rejects_bad_or_insufficient_data():
    with pytest.raises(ValueError, match="al menos"):
        run_trend_momentum_backtest(flat_bars(201))

    bad_bars = flat_bars(202)
    bad_bars[0]["high"] = 99
    with pytest.raises(ValueError, match="OHLCV"):
        run_trend_momentum_backtest(bad_bars)


def test_walk_forward_splits_chronologically_and_keeps_warmup(mocker):
    mocker.patch(
        "app.backtesting.engine.calculate_indicators",
        return_value={"data_sufficient": True, "indicators": {}},
    )
    mocker.patch(
        "app.backtesting.engine.generate_trend_momentum_signal",
        return_value={"direction": "none"},
    )
    bars = flat_bars(800)

    result = walk_forward_backtest(bars, train_fraction=0.7)

    assert result["method"] == "chronological_holdout_with_warmup"
    assert result["train_bars"] == 560
    assert result["test_bars_including_warmup"] == 440
    assert result["test_bars_scored"] == 240
    assert result["train"]["trade_count"] == 0
    assert result["out_of_sample"]["trade_count"] == 0
    assert "no predicen rentabilidad futura" in result["warning"]


def test_walk_forward_rejects_too_little_out_of_sample_data():
    with pytest.raises(ValueError, match="demasiado pequeño"):
        walk_forward_backtest(flat_bars(300), train_fraction=0.7)


def test_config_rejects_unreasonable_risk_and_slippage():
    with pytest.raises(ValueError, match="risk_per_trade"):
        BacktestConfig(risk_per_trade=0.02)
    with pytest.raises(ValueError, match="slippage_bps"):
        BacktestConfig(slippage_bps=101)
