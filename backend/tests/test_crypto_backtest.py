from datetime import datetime, timedelta, timezone

import pytest

from app.backtesting.crypto_engine import (
    CryptoBacktestConfig,
    run_crypto_trend_backtest,
    walk_forward_crypto_backtest,
)


def daily_bars(count: int) -> list[dict[str, object]]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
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


def test_crypto_backtest_uses_fractional_size_and_deducts_fees(mocker):
    mocker.patch(
        "app.backtesting.crypto_engine.generate_trend_momentum_signal",
        return_value={
            "direction": "long",
            "stop_loss": 99.0,
            "take_profit": 101.0,
        },
    )

    result = run_crypto_trend_backtest(
        daily_bars(205),
        CryptoBacktestConfig(
            initial_capital=10_000,
            risk_per_trade=0.01,
            quantity_increment=0.0001,
            minimum_order_size=0.0001,
        ),
    )

    trade = result["trades"][0]
    assert result["trade_count"] > 0
    assert trade["quantity"] % 1 != 0
    assert trade["fees"] > 0
    assert trade["risk_amount"] <= 100
    assert trade["exit_reason"] == "stop_ambiguous_bar"
    assert result["short_signals"] == "ignored_no_crypto_shorting"


def test_crypto_walk_forward_requires_enough_history_and_keeps_test_chronological(
    mocker,
):
    mocker.patch(
        "app.backtesting.crypto_engine.generate_trend_momentum_signal",
        return_value={"direction": "none"},
    )

    with pytest.raises(ValueError, match="demasiado pequeño"):
        walk_forward_crypto_backtest(daily_bars(600))

    result = walk_forward_crypto_backtest(daily_bars(730))

    assert result["method"] == "chronological_holdout_with_warmup"
    assert result["test_bars_scored"] == 220
    assert result["out_of_sample"]["trade_count"] == 0
    assert "fees taker" in result["warning"]
