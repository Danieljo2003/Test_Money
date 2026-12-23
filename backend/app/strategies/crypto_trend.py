"""Tendencia cripto en velas de 4 horas: solo largos, sin objetivo de ganancia.

Entra con tendencia alcista confirmada, protege con un stop fijo de 3 ATR y sale
cuando la tendencia se vuelve bajista. Las pocas ganancias grandes compensan
muchas pérdidas pequeñas, así que no se recortan con un take profit.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pandas as pd

STRATEGY_NAME = "crypto_trend_4h"
CRYPTO_TIMEFRAME = "4Hour"
CRYPTO_HISTORY_DAYS = 90
MINIMUM_BARS = 250


@dataclass(frozen=True)
class CryptoTrendParameters:
    minimum_adx: float = 15.0
    minimum_rsi: float = 45.0
    maximum_rsi: float = 80.0
    stop_atr_multiple: float = 3.0


def parse_timestamp(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def completed_four_hour_bars(
    hourly_bars: Sequence[dict[str, Any]],
    now: datetime,
) -> list[dict[str, Any]]:
    """Agrupa velas de 1 hora en velas de 4 horas UTC y descarta las abiertas."""
    completed = [
        bar
        for bar in hourly_bars
        if parse_timestamp(bar["timestamp"]) + timedelta(hours=1) <= now
    ]
    if not completed:
        return []
    frame = pd.DataFrame(completed)
    frame["timestamp"] = pd.to_datetime(
        frame["timestamp"], utc=True, format="ISO8601"
    )
    frame = frame.sort_values("timestamp").set_index("timestamp")
    data_end = frame.index[-1] + pd.Timedelta(hours=1)
    grouped = (
        frame.resample("4h")
        .agg(
            {
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum",
            }
        )
        .dropna()
    )
    grouped = grouped[grouped.index + pd.Timedelta(hours=4) <= data_end]
    return [
        {"timestamp": timestamp.isoformat(), **row}
        for timestamp, row in zip(
            grouped.index, grouped.to_dict("records"), strict=True
        )
    ]


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False, min_periods=span).mean()


def _wilder(series: pd.Series, periods: int = 14) -> pd.Series:
    return series.ewm(alpha=1 / periods, adjust=False, min_periods=periods).mean()


def crypto_trend_conditions(
    frame: pd.DataFrame,
    parameters: CryptoTrendParameters | None = None,
) -> pd.DataFrame:
    """Calcula las condiciones de cada vela usando solo datos hasta su cierre."""
    parameters = parameters or CryptoTrendParameters()
    close, high, low = frame["close"], frame["high"], frame["low"]
    ema_9, ema_20, ema_50, ema_200 = (_ema(close, span) for span in (9, 20, 50, 200))
    macd = _ema(close, 12) - _ema(close, 26)
    histogram = macd - _ema(macd, 9)

    delta = close.diff()
    gain = _wilder(delta.clip(lower=0))
    loss = _wilder(-delta.clip(upper=0))
    rsi = 100 - 100 / (1 + gain / loss)

    previous_close = close.shift()
    true_range = pd.concat(
        [high - low, (high - previous_close).abs(), (low - previous_close).abs()],
        axis=1,
    ).max(axis=1)
    upward, downward = high.diff(), -low.diff()
    positive = _wilder(upward.where((upward > downward) & (upward > 0), 0.0))
    negative = _wilder(downward.where((downward > upward) & (downward > 0), 0.0))
    adx = _wilder(100 * (positive - negative).abs() / (positive + negative))

    return pd.DataFrame(
        {
            "price_above_ema_200": close > ema_200,
            "ema_alignment": (ema_9 > ema_20) & (ema_20 > ema_50),
            "macd_positive": histogram > 0,
            "rsi_in_range": (rsi >= parameters.minimum_rsi)
            & (rsi < parameters.maximum_rsi),
            "adx_confirmed": adx >= parameters.minimum_adx,
            "trend_reversed": (close < ema_200)
            & (ema_9 < ema_20)
            & (ema_20 < ema_50)
            & (histogram < 0),
            "atr": _wilder(true_range),
        }
    )


ENTRY_CONDITIONS = (
    "price_above_ema_200",
    "ema_alignment",
    "macd_positive",
    "rsi_in_range",
    "adx_confirmed",
)


def generate_crypto_trend_signal(
    bars: Sequence[dict[str, Any]],
    parameters: CryptoTrendParameters | None = None,
) -> dict[str, Any]:
    """Evalúa la última vela de 4 horas cerrada: long, exit o none."""
    parameters = parameters or CryptoTrendParameters()
    if len(bars) < MINIMUM_BARS:
        return {
            "strategy": STRATEGY_NAME,
            "direction": "none",
            "reason": (
                f"Historial insuficiente: {len(bars)} de {MINIMUM_BARS} velas "
                "de 4 horas."
            ),
            "passed_conditions": [],
            "failed_conditions": ["data_sufficient"],
        }
    latest = crypto_trend_conditions(pd.DataFrame(bars), parameters).iloc[-1]
    passed = [name for name in ENTRY_CONDITIONS if bool(latest[name])]
    failed = [name for name in ENTRY_CONDITIONS if not bool(latest[name])]
    result: dict[str, Any] = {
        "strategy": STRATEGY_NAME,
        "passed_conditions": passed,
        "failed_conditions": failed,
    }
    if bool(latest["trend_reversed"]):
        return {
            **result,
            "direction": "exit",
            "reason": "La tendencia de 4 horas es bajista; no se compra y se cierra.",
        }
    atr = float(latest["atr"])
    if failed or not atr > 0:
        return {
            **result,
            "direction": "none",
            "reason": "No se cumplen todas las condiciones de tendencia en 4 horas.",
        }
    entry = float(bars[-1]["close"])
    return {
        **result,
        "direction": "long",
        "reason": "Tendencia alcista confirmada en velas de 4 horas.",
        "entry_price": entry,
        "stop_loss": entry - parameters.stop_atr_multiple * atr,
        "take_profit": None,
        "atr": atr,
    }
