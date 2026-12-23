from datetime import date, datetime, timedelta, timezone

import pytest

from app.strategies.equity_breakout import (
    CANDLES_PER_SESSION,
    NEW_YORK,
    completed_intraday_bars,
    generate_equity_breakout_signal,
    regular_session_bars,
)


def bar(moment: datetime, close: float, spread: float = 0.5) -> dict:
    return {
        "timestamp": moment.astimezone(timezone.utc).isoformat(),
        "open": close,
        "high": close + spread,
        "low": close - spread,
        "close": close,
        "volume": 1000.0,
    }


def sessions(count: int) -> list[date]:
    days, current = [], date(2026, 12, 22)
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current -= timedelta(days=1)
    return days[::-1]


def market(last_close: float, daily_close: float = 95.0):
    """Precio quieto en 100 durante 21 sesiones y una última vela distinta."""
    intraday = [
        bar(
            datetime(day.year, day.month, day.day, 9, 30, tzinfo=NEW_YORK)
            + timedelta(minutes=5 * index),
            100.0,
        )
        for day in sessions(21)
        for index in range(CANDLES_PER_SESSION)
    ]
    intraday[-1] = {**intraday[-1], "close": last_close}
    daily = [
        bar(datetime(day.year, day.month, day.day, tzinfo=NEW_YORK), daily_close, 1.0)
        for day in sessions(80)
    ]
    return intraday, daily


def test_close_above_twenty_session_high_buys_with_three_atr_stop():
    signal = generate_equity_breakout_signal(*market(101.0))

    assert signal["direction"] == "long"
    assert signal["entry_level"] == 100.5
    # El ATR de velas con 2 puntos de rango es 2.
    assert signal["stop_loss"] == pytest.approx(95.0)
    assert signal["take_profit"] is None


def test_close_below_ten_session_low_exits():
    assert generate_equity_breakout_signal(*market(99.0))["direction"] == "exit"


@pytest.mark.parametrize(
    ("last_close", "daily_close"),
    [(100.4, 95.0), (100.5, 95.0), (101.0, 120.0)],
)
def test_no_entry_without_breakout_or_uptrend(last_close, daily_close):
    signal = generate_equity_breakout_signal(*market(last_close, daily_close))
    assert signal["direction"] == "none"


def test_todays_daily_bar_does_not_change_the_signal():
    intraday, daily = market(101.0)
    changed = [*daily[:-1], {**daily[-1], "high": 500.0, "close": 500.0}]

    assert generate_equity_breakout_signal(
        intraday, changed
    ) == generate_equity_breakout_signal(intraday, daily)


def test_short_history_does_not_buy():
    intraday, daily = market(101.0)
    assert generate_equity_breakout_signal(intraday[-1560:], daily)["direction"] == "none"
    assert generate_equity_breakout_signal(intraday, daily[-50:])["direction"] == "none"


def test_open_and_extended_hours_candles_are_ignored():
    opening = datetime(2026, 12, 22, 9, 30, tzinfo=NEW_YORK)
    bars = [
        bar(opening - timedelta(minutes=5), 1.0),
        bar(opening, 2.0),
        bar(opening + timedelta(minutes=5), 3.0),
        bar(opening.replace(hour=16, minute=0), 4.0),
    ]

    assert [item["close"] for item in regular_session_bars(bars)] == [2.0, 3.0]
    completed = completed_intraday_bars(bars, opening + timedelta(minutes=9))
    assert [item["close"] for item in completed] == [2.0]
