"""Ruptura de máximos en velas de 5 minutos: solo largos en acciones y ETF.

Compra cuando una vela de 5 minutos cierra sobre el máximo de las 20 sesiones
anteriores en una acción con tendencia alcista. Vende cuando una vela cierra bajo
el mínimo de las 10 sesiones anteriores o toca un stop de 3 ATR diarios.
"""

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

STRATEGY_NAME = "equity_breakout_5min"
RATIONALE_PREFIX = "Ruptura de 5 minutos:"
TIMEFRAME = "5Min"
CANDLE = timedelta(minutes=5)
CANDLES_PER_SESSION = 78
ENTRY_CANDLES = 20 * CANDLES_PER_SESSION
EXIT_CANDLES = 10 * CANDLES_PER_SESSION
TREND_SESSIONS = 50
ATR_SESSIONS = 14
STOP_ATR_MULTIPLE = 3.0
# Días de calendario que cubren las sesiones necesarias con festivos.
INTRADAY_HISTORY_DAYS = 40
DAILY_HISTORY_DAYS = 200
NEW_YORK = ZoneInfo("America/New_York")
SESSION_START = time(9, 30)
SESSION_END = time(16, 0)


def parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def regular_session_bars(bars: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Descarta las velas de antes y después del horario regular."""
    return [
        bar
        for bar in bars
        if SESSION_START
        <= parse_timestamp(bar["timestamp"]).astimezone(NEW_YORK).time()
        < SESSION_END
    ]


def completed_intraday_bars(
    bars: Sequence[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    return [
        bar
        for bar in regular_session_bars(bars)
        if parse_timestamp(bar["timestamp"]) + CANDLE <= now
    ]


def sessions_before(
    bars: Sequence[dict[str, Any]],
    moment: datetime,
) -> list[dict[str, Any]]:
    """Velas diarias anteriores a la sesión de `moment`."""
    session = moment.astimezone(NEW_YORK).date()
    return [
        bar
        for bar in bars
        if parse_timestamp(bar["timestamp"]).astimezone(NEW_YORK).date() < session
    ]


def daily_atr(daily_bars: Sequence[dict[str, Any]]) -> float:
    frame = pd.DataFrame(daily_bars)
    previous_close = frame["close"].shift()
    true_range = pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - previous_close).abs(),
            (frame["low"] - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return float(true_range.ewm(alpha=1 / ATR_SESSIONS, adjust=False).mean().iloc[-1])


def generate_equity_breakout_signal(
    intraday_bars: Sequence[dict[str, Any]],
    daily_bars: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Evalúa la última vela cerrada: long, exit o none.

    Recibe solo velas de 5 minutos cerradas del horario regular y velas diarias
    de cualquier rango; de estas usa las anteriores a la sesión evaluada.
    """
    result: dict[str, Any] = {"strategy": STRATEGY_NAME, "direction": "none"}
    if len(intraday_bars) <= ENTRY_CANDLES:
        return {
            **result,
            "reason": (
                f"Historial insuficiente: {len(intraday_bars)} de "
                f"{ENTRY_CANDLES + 1} velas de 5 minutos."
            ),
        }
    latest = intraday_bars[-1]
    daily = sessions_before(daily_bars, parse_timestamp(latest["timestamp"]))
    if len(daily) < TREND_SESSIONS:
        return {
            **result,
            "reason": (
                f"Historial insuficiente: {len(daily)} de {TREND_SESSIONS} "
                "velas diarias."
            ),
        }

    close = float(latest["close"])
    entry_level = max(float(bar["high"]) for bar in intraday_bars[-ENTRY_CANDLES - 1 : -1])
    exit_level = min(float(bar["low"]) for bar in intraday_bars[-EXIT_CANDLES - 1 : -1])
    trend_average = (
        sum(float(bar["close"]) for bar in daily[-TREND_SESSIONS:]) / TREND_SESSIONS
    )
    stop_distance = STOP_ATR_MULTIPLE * daily_atr(daily)
    result.update(
        {
            "close": close,
            "entry_level": entry_level,
            "exit_level": exit_level,
            "trend_average": trend_average,
            "uptrend": close > trend_average,
        }
    )
    if close < exit_level:
        return {
            **result,
            "direction": "exit",
            "reason": "Cerró bajo el mínimo de las 10 sesiones anteriores.",
        }
    if close <= entry_level:
        return {
            **result,
            "reason": "Aún no supera el máximo de las 20 sesiones anteriores.",
        }
    if not result["uptrend"]:
        return {
            **result,
            "reason": "Superó el máximo, pero sigue bajo su promedio de 50 días.",
        }
    if not 0 < stop_distance < close:
        return {**result, "reason": "No se pudo calcular un stop válido."}
    return {
        **result,
        "direction": "long",
        "reason": "Cerró sobre el máximo de las 20 sesiones anteriores.",
        "entry_price": close,
        "stop_loss": close - stop_distance,
        "take_profit": None,
        "strength": close / entry_level,
    }
