from datetime import datetime, timedelta

import pytest

import app.main as main
from app.strategies.candle_patterns import (
    detect_patterns,
    generate_candle_pattern_signal,
    last_candle_direction,
)
from app.strategies.equity_breakout import NEW_YORK

OPENING = datetime(2026, 12, 22, 9, 30, tzinfo=NEW_YORK)


def bar(moment, candle, volume=100.0):
    open_, high, low, close = candle
    return {
        "timestamp": moment.isoformat(),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


# Rango diario normal de 2 puntos.
DAILY = [
    bar(OPENING.replace(hour=0, minute=0) - timedelta(days=days), (100, 101, 99, 100))
    for days in range(30, 0, -1)
]
# Baja despacio, con cuerpos de 0.1.
FALLING = [
    (100 - i / 10, 100.02 - i / 10, 99.88 - i / 10, 99.9 - i / 10) for i in range(20)
]
PATTERNS = {
    "envolvente alcista": [(98.0, 98.45, 97.95, 98.4)],
    "martillo": [(98.0, 98.06, 97.5, 98.05)],
    "estrella de la mañana": [
        (98.0, 98.0, 97.0, 97.0),
        (97.0, 97.1, 96.9, 97.05),
        (97.05, 97.9, 97.0, 97.8),
    ],
    "tres velas alcistas": [
        (98.0, 98.6, 97.9, 98.5),
        (98.5, 99.1, 98.4, 99.0),
        (99.0, 99.6, 98.9, 99.5),
    ],
    "vela alcista de cuerpo completo": [(98.0, 99.0, 98.0, 99.0)],
    "ruptura hacia arriba de vela interior": [
        (98.0, 98.6, 97.4, 98.1),
        (98.1, 98.3, 97.9, 98.0),
        (98.0, 98.9, 97.9, 98.8),
    ],
}


def session(candles, start=OPENING, volumes=None):
    return [
        bar(start + timedelta(minutes=5 * i), candle, (volumes or {}).get(i, 100.0))
        for i, candle in enumerate(candles)
    ]


def mirror(candles):
    return [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in candles]


@pytest.mark.parametrize("name", PATTERNS)
def test_each_bullish_pattern_is_recognized_and_its_mirror_is_bearish(name):
    candles = [*FALLING, *PATTERNS[name]]
    bullish, bearish = detect_patterns(session(candles))
    assert name in bullish
    assert bearish == []

    bullish, bearish = detect_patterns(session(mirror(candles)))
    assert bullish == []
    assert len(bearish) >= 1


def test_quiet_candles_have_no_pattern():
    assert detect_patterns(session(FALLING)) == ([], [])


@pytest.mark.parametrize("bullish", [True, False])
def test_pattern_opens_only_on_its_side_of_the_day_average(bullish):
    candles = [*FALLING, *PATTERNS["vela alcista de cuerpo completo"]]
    if not bullish:
        candles = mirror(candles)
    # Con el volumen al final del día, el promedio queda del lado del patrón.
    favorable = session(candles, volumes={18: 1e6, 19: 1e6})
    against = session(candles, volumes={0: 1e6})

    signal = generate_candle_pattern_signal(favorable, DAILY)
    side = 1 if bullish else -1
    assert signal["direction"] == ("long" if bullish else "short")
    assert signal["stop_loss"] == pytest.approx(signal["close"] - side)
    assert signal["take_profit"] == pytest.approx(signal["close"] + 2 * side)

    blocked = generate_candle_pattern_signal(against, DAILY)
    assert blocked["direction"] == "none"
    assert "contra el promedio" in blocked["reason"]


def test_patterns_near_the_close_do_not_open():
    candles = [*FALLING, *PATTERNS["vela alcista de cuerpo completo"]]
    late = session(
        candles, OPENING.replace(hour=13, minute=25), volumes={18: 1e6, 19: 1e6}
    )
    signal = generate_candle_pattern_signal(late, DAILY)
    assert signal["direction"] == "none"
    assert "horario" in signal["reason"]


@pytest.mark.parametrize(
    ("closes", "expected"),
    [((100, 101), "long"), ((101, 100), "short"), ((100, 100), "none"), ((100,), "none")],
)
def test_last_candle_direction(closes, expected):
    assert last_candle_direction([{"close": close} for close in closes]) == expected


def test_scan_shows_patterns_against_the_nasdaq_as_waiting(mocker):
    client = mocker.Mock()
    client.get_historical_bars.return_value = {"bars": []}
    mocker.patch(
        "app.main.completed_intraday_bars",
        return_value=[{"close": 100.0}, {"close": 101.0}],
    )
    symbols = [
        {"direction": "long", "reason": "Martillo."},
        {"direction": "short", "reason": "Estrella fugaz."},
    ]
    main._require_nasdaq(client, symbols, OPENING)

    assert [item["direction"] for item in symbols] == ["long", "none"]
    assert symbols[1]["reason"] == "Estrella fugaz. El Nasdaq no acompaña; no abre."
