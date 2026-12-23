from datetime import datetime, timedelta, timezone

import pytest

from app.strategies.crypto_trend import (
    completed_four_hour_bars,
    generate_crypto_trend_signal,
)

START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def bars_from_closes(closes, step=timedelta(hours=4)):
    return [
        {
            "timestamp": (START + step * index).isoformat(),
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": 10.0,
        }
        for index, close in enumerate(closes)
    ]


def trend(step: float, count: int = 300) -> list[float]:
    """Tendencia acelerada con retrocesos, para que el RSI no llegue a 100."""
    closes, price = [], 1000.0
    for index in range(count):
        price += step * (1 + index / 100) * (-1.2 if index % 3 == 0 else 1.5)
        closes.append(price)
    return closes


def test_hourly_bars_are_grouped_and_open_groups_are_dropped():
    hourly = bars_from_closes(range(100, 110), timedelta(hours=1))

    result = completed_four_hour_bars(hourly, START + timedelta(hours=10))

    assert len(result) == 2
    assert result[0]["open"] == 100
    assert result[0]["close"] == 103
    assert result[0]["high"] == pytest.approx(103 * 1.01)
    assert result[0]["volume"] == 40
    assert result[1]["timestamp"] == (START + timedelta(hours=4)).isoformat()


def test_unclosed_hour_does_not_complete_a_group():
    hourly = bars_from_closes(range(100, 104), timedelta(hours=1))

    assert completed_four_hour_bars(hourly, START + timedelta(hours=3.5)) == []


def test_uptrend_buys_with_three_atr_stop_and_no_target():
    signal = generate_crypto_trend_signal(bars_from_closes(trend(1.0)))

    assert signal["direction"] == "long"
    assert signal["take_profit"] is None
    assert signal["entry_price"] - signal["stop_loss"] == pytest.approx(
        3 * signal["atr"]
    )


def test_downtrend_exits():
    assert (
        generate_crypto_trend_signal(bars_from_closes(trend(-0.5)))["direction"]
        == "exit"
    )


def test_short_history_never_trades():
    signal = generate_crypto_trend_signal(bars_from_closes(trend(1.0, 200)))

    assert signal["direction"] == "none"
    assert signal["failed_conditions"] == ["data_sufficient"]
