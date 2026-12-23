"""Patrones de velas de 5 minutos, en largo y en corto.

Abre a favor de un patrón alcista si el precio está sobre el promedio del día, o
de uno bajista si está por debajo. Sale por objetivo, por stop o antes del cierre.
"""

from collections.abc import Sequence
from datetime import time
from typing import Any

from app.strategies.equity_breakout import (
    ATR_SESSIONS,
    NEW_YORK,
    daily_atr,
    parse_timestamp,
    sessions_before,
)
from app.strategies.intraday_impulse import volume_weighted_average

STRATEGY_NAME = "candle_patterns_5min"
RATIONALE_PREFIX = "Velas de 5 minutos:"
STOP_ATR = 0.5
TARGET_ATR = 1.0
# Velas con que se mide el cuerpo y el volumen normales.
AVERAGE_CANDLES = 20
# Velas que definen si el precio venía subiendo o bajando.
PRIOR_CANDLES = 5
FIRST_ENTRY_CANDLE = time(9, 55)
LAST_ENTRY_CANDLE = time(14, 55)

BULLISH_NAMES = {
    "engulfing": "envolvente alcista",
    "hammer": "martillo",
    "star": "estrella de la mañana",
    "three": "tres velas alcistas",
    "marubozu": "vela alcista de cuerpo completo",
    "inside": "ruptura hacia arriba de vela interior",
}
BEARISH_NAMES = {
    "engulfing": "envolvente bajista",
    "hammer": "estrella fugaz",
    "star": "estrella de la tarde",
    "three": "tres velas bajistas",
    "marubozu": "vela bajista de cuerpo completo",
    "inside": "ruptura hacia abajo de vela interior",
}


def _bullish_patterns(
    candles: Sequence[tuple[float, float, float, float]],
    average_body: float,
) -> list[str]:
    """Patrones alcistas al cierre de la última vela (apertura, máx, mín, cierre)."""
    open_2, high_2, low_2, close_2 = candles[-3]
    open_1, high_1, low_1, close_1 = candles[-2]
    open_0, high_0, low_0, close_0 = candles[-1]
    body_2, body_1, body_0 = (
        abs(close_2 - open_2),
        abs(close_1 - open_1),
        abs(close_0 - open_0),
    )
    candle_range = max(high_0 - low_0, 1e-9)
    upper_wick = high_0 - max(open_0, close_0)
    lower_wick = min(open_0, close_0) - low_0
    was_falling = close_1 < candles[-2 - PRIOR_CANDLES][3]
    is_up = close_0 > open_0

    found = []
    if (
        is_up
        and close_1 < open_1
        and close_0 >= open_1
        and open_0 <= close_1
        and body_0 > body_1
        and body_0 > average_body
        and was_falling
    ):
        found.append("engulfing")
    if (
        lower_wick > 2 * body_0
        and upper_wick < 0.3 * candle_range
        and candle_range > 1.5 * average_body
        and was_falling
    ):
        found.append("hammer")
    if (
        is_up
        and close_2 < open_2
        and body_2 > average_body
        and body_1 < 0.5 * body_2
        and close_0 > (open_2 + close_2) / 2
    ):
        found.append("star")
    if (
        is_up
        and close_1 > open_1
        and close_2 > open_2
        and close_0 > close_1 > close_2
        and body_0 > average_body
        and body_1 > average_body
    ):
        found.append("three")
    if is_up and body_0 > 0.85 * candle_range and body_0 > 2 * average_body:
        found.append("marubozu")
    if high_1 < high_2 and low_1 > low_2 and close_0 > high_2:
        found.append("inside")
    return found


def detect_patterns(bars: Sequence[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """Devuelve los nombres de los patrones alcistas y bajistas."""
    candles = [
        tuple(float(bar[key]) for key in ("open", "high", "low", "close"))
        for bar in bars[-AVERAGE_CANDLES:]
    ]
    if len(candles) < AVERAGE_CANDLES:
        return [], []
    average_body = sum(abs(item[3] - item[0]) for item in candles) / len(candles)
    # Un patrón bajista es el alcista visto en un espejo.
    mirrored = [
        (-open_, -low, -high, -close) for open_, high, low, close in candles
    ]
    return (
        [BULLISH_NAMES[key] for key in _bullish_patterns(candles, average_body)],
        [BEARISH_NAMES[key] for key in _bullish_patterns(mirrored, average_body)],
    )


def last_candle_direction(bars: Sequence[dict[str, Any]]) -> str:
    """Hacia dónde cerró la última vela respecto a la anterior."""
    if len(bars) < 2:
        return "none"
    change = float(bars[-1]["close"]) - float(bars[-2]["close"])
    return "long" if change > 0 else "short" if change < 0 else "none"


def generate_candle_pattern_signal(
    intraday_bars: Sequence[dict[str, Any]],
    daily_bars: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Evalúa la última vela cerrada: long, short o none.

    Recibe solo velas de 5 minutos cerradas del horario regular y velas diarias
    de cualquier rango; de estas usa las anteriores a la sesión evaluada.
    """
    result: dict[str, Any] = {"strategy": STRATEGY_NAME, "direction": "none"}
    if len(intraday_bars) < AVERAGE_CANDLES:
        return {**result, "reason": "Historial insuficiente de velas de 5 minutos."}
    latest = intraday_bars[-1]
    moment = parse_timestamp(latest["timestamp"]).astimezone(NEW_YORK)
    daily = sessions_before(daily_bars, moment)
    if len(daily) <= ATR_SESSIONS:
        return {**result, "reason": "Historial diario insuficiente."}

    close = float(latest["close"])
    day_average = volume_weighted_average(intraday_bars, moment.date())
    bullish, bearish = detect_patterns(intraday_bars)
    result.update({"close": close, "day_average": day_average})
    if bullish and close > day_average:
        direction, side, names = "long", 1, bullish
    elif bearish and close < day_average:
        direction, side, names = "short", -1, bearish
    elif bullish or bearish:
        pattern = (bullish or bearish)[0].capitalize()
        return {**result, "reason": f"{pattern}, pero contra el promedio del día."}
    else:
        return {**result, "reason": "Sin patrón en la última vela."}

    description = " y ".join(names).capitalize()
    if not FIRST_ENTRY_CANDLE <= moment.time() <= LAST_ENTRY_CANDLE:
        return {**result, "reason": f"{description}, fuera del horario de entrada."}
    atr = daily_atr(daily)
    if not 0 < atr < close / 2:
        return {**result, "reason": "No se pudo calcular el rango diario."}
    recent = intraday_bars[-AVERAGE_CANDLES:]
    average_volume = sum(float(bar["volume"]) for bar in recent) / len(recent)
    return {
        **result,
        "direction": direction,
        "reason": f"{description}.",
        "entry_price": close,
        "stop_loss": close - side * STOP_ATR * atr,
        "take_profit": close + side * TARGET_ATR * atr,
        "strength": float(latest["volume"]) / max(average_volume, 1.0),
    }
