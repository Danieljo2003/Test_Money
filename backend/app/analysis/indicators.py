from collections.abc import Sequence
from typing import Any

import numpy as np
import pandas as pd


def _last_number(series: pd.Series) -> float | None:
    value = series.iloc[-1]
    if pd.isna(value) or not np.isfinite(value):
        return None
    return round(float(value), 6)


def _session_vwap(frame: pd.DataFrame) -> pd.Series:
    timestamps = pd.to_datetime(frame["timestamp"], utc=True)
    session_dates = timestamps.dt.tz_convert("America/New_York").dt.date
    typical_price = (frame["high"] + frame["low"] + frame["close"]) / 3
    weighted_price = typical_price * frame["volume"]
    cumulative_volume = frame["volume"].groupby(session_dates).cumsum()
    cumulative_weighted_price = weighted_price.groupby(session_dates).cumsum()
    return cumulative_weighted_price.div(cumulative_volume.replace(0, np.nan))


def calculate_indicators(bars: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if not bars:
        return {
            "bar_count": 0,
            "data_sufficient": False,
            "missing_indicators": ["all"],
            "indicators": None,
        }

    frame = pd.DataFrame(bars)
    required = {"timestamp", "high", "low", "close", "volume"}
    missing_columns = required.difference(frame.columns)
    if missing_columns:
        raise ValueError(
            f"Faltan campos de barras requeridos: {', '.join(sorted(missing_columns))}"
        )

    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    for column in ("high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame[list(required)].isna().any().any():
        raise ValueError("Las barras contienen fechas o valores numéricos inválidos")
    if (
        (frame["high"] < frame["low"]).any()
        or (frame["high"] < frame["close"]).any()
        or (frame["low"] > frame["close"]).any()
        or (frame["volume"] < 0).any()
        or (frame["close"] <= 0).any()
    ):
        raise ValueError("Las barras contienen precios o volúmenes fuera de rango")

    frame = frame.sort_values("timestamp").reset_index(drop=True)
    close = frame["close"]
    high = frame["high"]
    low = frame["low"]
    volume = frame["volume"]

    ema_9 = close.ewm(span=9, adjust=False, min_periods=9).mean()
    ema_20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    ema_50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema_200 = close.ewm(span=200, adjust=False, min_periods=200).mean()
    sma_20 = close.rolling(20, min_periods=20).mean()

    delta = close.diff()
    average_gain = delta.clip(lower=0).ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()
    average_loss = -delta.clip(upper=0).ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()
    relative_strength = average_gain.div(average_loss.replace(0, np.nan))
    rsi = 100 - 100 / (1 + relative_strength)
    rsi = rsi.mask((average_loss == 0) & (average_gain > 0), 100)
    rsi = rsi.mask((average_loss == 0) & (average_gain == 0), 50)

    macd_line = (
        close.ewm(span=12, adjust=False, min_periods=12).mean()
        - close.ewm(span=26, adjust=False, min_periods=26).mean()
    )
    macd_signal = macd_line.ewm(span=9, adjust=False, min_periods=9).mean()

    previous_close = close.shift(1)
    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_14 = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()

    upward_move = high.diff()
    downward_move = -low.diff()
    positive_dm = upward_move.where(
        (upward_move > downward_move) & (upward_move > 0),
        0.0,
    )
    negative_dm = downward_move.where(
        (downward_move > upward_move) & (downward_move > 0),
        0.0,
    )
    smoothed_tr = true_range.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()
    positive_di = 100 * positive_dm.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean().div(smoothed_tr.replace(0, np.nan))
    negative_di = 100 * negative_dm.ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean().div(smoothed_tr.replace(0, np.nan))
    dx = 100 * (positive_di - negative_di).abs().div(
        (positive_di + negative_di).replace(0, np.nan)
    )
    adx_14 = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()

    bollinger_std = close.rolling(20, min_periods=20).std(ddof=0)
    volume_sma_20 = volume.rolling(20, min_periods=20).mean()
    returns = np.log(close).diff()
    realized_volatility_20 = returns.rolling(20, min_periods=20).std(ddof=0)
    momentum_10 = close.div(close.shift(10)).sub(1)
    support_20 = low.rolling(20, min_periods=20).min()
    resistance_20 = high.rolling(20, min_periods=20).max()
    previous_support_20 = low.shift(1).rolling(20, min_periods=20).min()
    previous_resistance_20 = high.shift(1).rolling(20, min_periods=20).max()

    latest_close = _last_number(close)
    latest_ema_20 = _last_number(ema_20)
    latest_ema_50 = _last_number(ema_50)
    latest_adx = _last_number(adx_14)
    latest_atr = _last_number(atr_14)
    if latest_adx is not None and latest_adx < 20:
        regime = "lateral"
    elif (
        latest_adx is not None
        and latest_close is not None
        and latest_ema_20 is not None
        and latest_ema_50 is not None
        and latest_close > latest_ema_20 > latest_ema_50
        and latest_adx >= 25
    ):
        regime = "alcista"
    elif (
        latest_adx is not None
        and latest_close is not None
        and latest_ema_20 is not None
        and latest_ema_50 is not None
        and latest_close < latest_ema_20 < latest_ema_50
        and latest_adx >= 25
    ):
        regime = "bajista"
    else:
        regime = "indefinido"

    latest_rsi = _last_number(rsi)
    latest_volume_sma = _last_number(volume_sma_20)
    previous_ema_9 = _last_number(ema_9.iloc[:-1]) if len(ema_9) > 1 else None
    previous_ema_20 = _last_number(ema_20.iloc[:-1]) if len(ema_20) > 1 else None
    if (
        previous_ema_9 is None
        or previous_ema_20 is None
        or _last_number(ema_9) is None
        or latest_ema_20 is None
    ):
        trend_change = "indefinido"
    elif previous_ema_9 <= previous_ema_20 and _last_number(ema_9) > latest_ema_20:
        trend_change = "alcista"
    elif previous_ema_9 >= previous_ema_20 and _last_number(ema_9) < latest_ema_20:
        trend_change = "bajista"
    else:
        trend_change = "sin_cruce"
    latest_previous_support = _last_number(previous_support_20)
    latest_previous_resistance = _last_number(previous_resistance_20)
    latest_close_value = float(close.iloc[-1])
    available = {
        "rsi_14": latest_rsi,
        "macd": _last_number(macd_line),
        "macd_signal": _last_number(macd_signal),
        "macd_histogram": _last_number(macd_line - macd_signal),
        "ema_9": _last_number(ema_9),
        "ema_20": latest_ema_20,
        "ema_50": latest_ema_50,
        "ema_200": _last_number(ema_200),
        "close": latest_close,
        "sma_20": _last_number(sma_20),
        "atr_14": _last_number(atr_14),
        "adx_14": latest_adx,
        "bollinger_upper": _last_number(sma_20 + 2 * bollinger_std),
        "bollinger_middle": _last_number(sma_20),
        "bollinger_lower": _last_number(sma_20 - 2 * bollinger_std),
        "vwap_session": _last_number(_session_vwap(frame)),
        "volume": _last_number(volume),
        "volume_sma_20": latest_volume_sma,
        "volume_confirmed": (
            bool(volume.iloc[-1] > latest_volume_sma)
            if latest_volume_sma is not None
            else None
        ),
        "support_20": _last_number(support_20),
        "resistance_20": _last_number(resistance_20),
        "breakout_up": (
            latest_close_value > latest_previous_resistance
            if latest_previous_resistance is not None
            else None
        ),
        "breakout_down": (
            latest_close_value < latest_previous_support
            if latest_previous_support is not None
            else None
        ),
        "trend_change": trend_change,
        "pullback_to_ema_20": (
            abs(latest_close_value - latest_ema_20) <= latest_atr
            if latest_ema_20 is not None and latest_atr is not None
            else None
        ),
        "momentum_10": _last_number(momentum_10),
        "realized_volatility_20": _last_number(realized_volatility_20),
        "market_regime": regime,
        "overbought": latest_rsi > 70 if latest_rsi is not None else None,
        "oversold": latest_rsi < 30 if latest_rsi is not None else None,
    }
    return {
        "bar_count": len(frame),
        "data_sufficient": len(frame) >= 200,
        "missing_indicators": [
            name for name, value in available.items() if value is None
        ],
        "indicators": available,
    }
