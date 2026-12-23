from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.backtesting.crypto_engine import (
    CryptoBacktestConfig,
    run_crypto_trend_backtest,
    walk_forward_crypto_backtest,
)
from app.strategies.crypto_trend import ENTRY_CONDITIONS


def four_hour_bars(count: int) -> list[dict[str, object]]:
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "timestamp": start + timedelta(hours=4 * index),
            "open": 100.0,
            "high": 102.0,
            "low": 98.0,
            "close": 100.0,
            "volume": 1000.0,
        }
        for index in range(count)
    ]


def patch_conditions(mocker, count, *, entry, reversal=(), atr=1.0):
    conditions = pd.DataFrame({name: [False] * count for name in ENTRY_CONDITIONS})
    conditions.loc[list(entry), list(ENTRY_CONDITIONS)] = True
    conditions["trend_reversed"] = [index in reversal for index in range(count)]
    conditions["atr"] = atr
    mocker.patch(
        "app.backtesting.crypto_engine.crypto_trend_conditions",
        return_value=conditions,
    )


CONFIG = CryptoBacktestConfig(
    initial_capital=10_000,
    risk_per_trade=0.01,
    quantity_increment=0.0001,
    minimum_order_size=0.0001,
)


def test_stop_exit_uses_fractional_size_and_deducts_fees(mocker):
    patch_conditions(mocker, 260, entry=[252], atr=0.5)

    result = run_crypto_trend_backtest(four_hour_bars(260), CONFIG)

    trade = result["trades"][0]
    assert result["trade_count"] == 1
    assert trade["quantity"] % 1 != 0
    assert trade["fees"] > 0
    assert trade["risk_amount"] <= 100
    assert trade["exit_reason"] == "stop"
    assert trade["stop_loss"] == 98.5
    assert result["short_signals"] == "ignored_no_crypto_shorting"


def test_trend_reversal_exits_at_the_next_open(mocker):
    bars = four_hour_bars(265)
    patch_conditions(mocker, 265, entry=[252], reversal=[258], atr=5.0)

    result = run_crypto_trend_backtest(bars, CONFIG)

    trade = result["trades"][0]
    assert trade["entry_time"] == bars[253]["timestamp"].isoformat()
    assert trade["exit_time"] == bars[259]["timestamp"].isoformat()
    assert trade["exit_reason"] == "trend_reversal"


def test_walk_forward_requires_enough_history_and_stays_chronological():
    with pytest.raises(ValueError, match="demasiado pequeño"):
        walk_forward_crypto_backtest(four_hour_bars(800))

    result = walk_forward_crypto_backtest(four_hour_bars(1000))

    assert result["method"] == "chronological_holdout_with_warmup"
    assert result["test_bars_scored"] == 300
    assert result["out_of_sample"]["trade_count"] == 0
    assert "fees taker" in result["warning"]
