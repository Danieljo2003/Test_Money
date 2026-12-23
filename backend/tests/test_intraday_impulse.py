from datetime import datetime, timedelta

import pytest

from app.strategies.equity_breakout import NEW_YORK
from app.strategies.intraday_impulse import (
    crossed_day_average,
    generate_intraday_impulse_signal,
)

OPENING = datetime(2026, 12, 22, 9, 30, tzinfo=NEW_YORK)


def bar(moment, close, spread=0.0):
    return {
        "timestamp": moment.isoformat(),
        "open": close,
        "high": close + spread,
        "low": close - spread,
        "close": close,
        "volume": 100.0,
    }


# Cierre anterior 100 y rango diario normal de 2 puntos.
DAILY = [
    bar(OPENING.replace(hour=0, minute=0) - timedelta(days=days), 100.0, 1.0)
    for days in range(30, 0, -1)
]


def session(*closes, start=OPENING):
    return [bar(start + timedelta(minutes=5 * i), c) for i, c in enumerate(closes)]


@pytest.mark.parametrize(
    ("last", "direction", "stop", "target"),
    [(103.0, "long", 102.0, 105.0), (97.0, "short", 98.0, 95.0)],
)
def test_impulse_beyond_daily_range_opens_in_its_direction(last, direction, stop, target):
    signal = generate_intraday_impulse_signal(session(*[100.0] * 6, last), DAILY)

    assert signal["direction"] == direction
    assert signal["stop_loss"] == pytest.approx(stop)
    assert signal["take_profit"] == pytest.approx(target)
    assert (signal["entry_level"], signal["exit_level"]) == pytest.approx((102.0, 98.0))


def test_normal_moves_do_not_open():
    signal = generate_intraday_impulse_signal(session(*[100.0] * 6, 101.9), DAILY)
    assert signal["direction"] == "none"


def test_impulse_that_lost_the_day_average_does_not_open():
    signal = generate_intraday_impulse_signal(session(*[106.0] * 6, 103.0), DAILY)

    assert signal["direction"] == "none"
    assert crossed_day_average(signal, "long")
    assert not crossed_day_average(signal, "short")


@pytest.mark.parametrize("candles", [2, 61])
def test_entries_wait_for_the_first_half_hour_and_stop_in_the_afternoon(candles):
    signal = generate_intraday_impulse_signal(
        session(*[100.0] * (candles - 1), 103.0), DAILY
    )
    assert signal["direction"] == "none"
    assert "horario" in signal["reason"]


def test_day_average_uses_only_the_current_session():
    yesterday = session(*[50.0] * 10, start=OPENING - timedelta(days=1))
    signal = generate_intraday_impulse_signal(
        [*yesterday, *session(*[100.0] * 6, 103.0)], DAILY
    )
    assert signal["day_average"] == pytest.approx(703 / 7)
