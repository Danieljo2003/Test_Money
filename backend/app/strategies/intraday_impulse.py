"""Impulso del día en velas de 5 minutos, en largo y en corto.

Apuesta a favor de una acción que se aleja de su cierre anterior más que su rango
diario normal: compra si sube y vende en corto si baja. Sale por objetivo, por
stop, si el precio cruza el promedio del día o antes del cierre. No deja
posiciones de un día para otro.
"""

from collections.abc import Sequence
from datetime import date, time, timedelta
from typing import Any

from app.strategies.equity_breakout import (
    ATR_SESSIONS,
    NEW_YORK,
    daily_atr,
    parse_timestamp,
    sessions_before,
)

STRATEGY_NAME = "intraday_impulse_5min"
RATIONALE_PREFIX = "Sube o baja en 5 minutos:"
ENTRY_ATR = 1.0
STOP_ATR = 0.5
TARGET_ATR = 1.0
# Inicio de la primera y la última vela que pueden abrir una operación.
FIRST_ENTRY_CANDLE = time(9, 55)
LAST_ENTRY_CANDLE = time(14, 25)
MINIMUM_TIME_TO_CLOSE = timedelta(minutes=45)
# El ciclo de las 15:55 debe alcanzar a cerrar todo.
CLOSE_BEFORE_SESSION_END = timedelta(minutes=6)


def volume_weighted_average(
    intraday_bars: Sequence[dict[str, Any]],
    day: date,
) -> float:
    """Promedio del día ponderado por volumen (VWAP) hasta la última vela."""
    session = [
        bar
        for bar in intraday_bars
        if parse_timestamp(bar["timestamp"]).astimezone(NEW_YORK).date() == day
    ]
    volume = sum(float(bar["volume"]) for bar in session)
    if volume <= 0:
        return float(intraday_bars[-1]["close"])
    return (
        sum(
            (float(bar["high"]) + float(bar["low"]) + float(bar["close"]))
            / 3
            * float(bar["volume"])
            for bar in session
        )
        / volume
    )


def generate_intraday_impulse_signal(
    intraday_bars: Sequence[dict[str, Any]],
    daily_bars: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Evalúa la última vela cerrada: long, short o none.

    Recibe solo velas de 5 minutos cerradas del horario regular y velas diarias
    de cualquier rango; de estas usa las anteriores a la sesión evaluada.
    """
    result: dict[str, Any] = {"strategy": STRATEGY_NAME, "direction": "none"}
    if not intraday_bars:
        return {**result, "reason": "No hay velas de 5 minutos disponibles."}
    latest = intraday_bars[-1]
    moment = parse_timestamp(latest["timestamp"]).astimezone(NEW_YORK)
    daily = sessions_before(daily_bars, moment)
    if len(daily) <= ATR_SESSIONS:
        return {**result, "reason": "Historial diario insuficiente."}

    close = float(latest["close"])
    day_average = volume_weighted_average(intraday_bars, moment.date())
    previous_close = float(daily[-1]["close"])
    atr = daily_atr(daily)
    result.update(
        {
            "close": close,
            "entry_level": previous_close + ENTRY_ATR * atr,
            "exit_level": previous_close - ENTRY_ATR * atr,
            "day_average": day_average,
        }
    )
    if not 0 < atr < previous_close / 2:
        return {**result, "reason": "No se pudo calcular el rango diario."}
    impulse = (close - previous_close) / atr
    if abs(impulse) <= ENTRY_ATR:
        return {**result, "reason": "Se mueve dentro de su rango diario normal."}
    side = 1 if impulse > 0 else -1
    if side * (close - day_average) <= 0:
        return {**result, "reason": "El impulso ya perdió el promedio del día."}
    if not FIRST_ENTRY_CANDLE <= moment.time() <= LAST_ENTRY_CANDLE:
        return {**result, "reason": "Hay impulso, pero está fuera del horario de entrada."}
    return {
        **result,
        "direction": "long" if side > 0 else "short",
        "reason": (
            "Sube más que su rango diario normal."
            if side > 0
            else "Baja más que su rango diario normal."
        ),
        "entry_price": close,
        "stop_loss": close - side * STOP_ATR * atr,
        "take_profit": close + side * TARGET_ATR * atr,
        "strength": abs(impulse),
    }


def crossed_day_average(signal: dict[str, Any], direction: str) -> bool:
    """Indica si el precio ya cruzó el promedio del día en contra."""
    if "day_average" not in signal:
        return False
    if direction == "long":
        return signal["close"] < signal["day_average"]
    return signal["close"] > signal["day_average"]
