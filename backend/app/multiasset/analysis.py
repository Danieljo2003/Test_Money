"""Régimen, estrategia y puntuación. Funciones puras sobre velas cerradas."""

from dataclasses import dataclass, field
from math import isfinite
from typing import Any

import numpy as np
import pandas as pd

from app.analysis.indicators import calculate_indicators
from app.multiasset.universe import Asset
from app.strategies.candle_patterns import detect_patterns

WEIGHTS = {
    "tendencia": 30,
    "momento": 25,
    "volumen": 15,
    "beneficio_riesgo": 20,
    "contexto": 10,
}
MINIMUM_BARS = 200
# 60 y MACD en cualquiera de las dos velas: cerca de 25% más operaciones que con
# 70 y MACD diario obligatorio, con retorno similar en la prueba de 2025-2026.
BUY_SCORE = 60
MINIMUM_REWARD_RISK = 2.0
STOP_ATR = 2.0
TARGET_ATR = 5.0
IMPULSE_ATR = 1.0
BREAKOUT_DAYS = 55
EXTREME_VOLATILITY_RATIO = 2.0

BULLISH, BEARISH, SIDEWAYS, EXTREME = (
    "tendencia_alcista", "tendencia_bajista", "lateral", "volatilidad_extrema",
)


@dataclass
class Evaluation:
    symbol: str
    price: float
    regime_1h: str
    regime_1d: str
    strategy: str  # la mejor de las que dan señal
    signals: list[str]  # todas las que dan señal
    score: float
    components: dict[str, float | None]
    stop: float
    target: float
    reward_risk: float
    setup_valid: bool
    above_ema_200: bool
    invalidated: bool
    reason: str
    returns: pd.Series = field(repr=False)


@dataclass
class Candidate:
    """Lo que propone una estrategia para un activo."""

    strategy: str
    reason: str
    target: float
    reward_risk: float
    components: dict[str, float | None]
    score: float

    @property
    def tradable(self) -> bool:
        return self.score >= BUY_SCORE and self.reward_risk >= MINIMUM_REWARD_RISK


def _clip(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def classify_regime(bars: list[dict[str, Any]], indicators: dict[str, Any]) -> str:
    returns = np.log(pd.Series([bar["close"] for bar in bars])).diff()
    volatility = returns.rolling(20).std(ddof=0).dropna()
    typical = float(volatility.tail(120).median())
    if typical > 0 and volatility.iloc[-1] / typical >= EXTREME_VOLATILITY_RATIO:
        return EXTREME
    close, fast, slow = (indicators[k] for k in ("close", "ema_20", "ema_50"))
    if (indicators["adx_14"] or 0) >= 20:
        if close > fast > slow:
            return BULLISH
        if close < fast < slow:
            return BEARISH
    return SIDEWAYS


def weighted_score(components: dict[str, float | None]) -> float:
    """Si falta un dato, su peso se reparte entre los demás."""
    available = {k: v for k, v in components.items() if v is not None}
    weight = sum(WEIGHTS[k] for k in available)
    if not weight:
        return 0.0
    return round(100 * sum(WEIGHTS[k] * v for k, v in available.items()) / weight, 1)


def net_reward_risk(asset: Asset, entry: float, stop: float, target: float) -> float:
    cost = 2 * asset.cost_rate * entry
    risk = entry - stop + cost
    return (target - entry - cost) / risk if risk > 0 else 0.0


def evaluate(
    asset: Asset,
    price: float,
    bars_1h: list[dict[str, Any]],
    bars_1d: list[dict[str, Any]],
    context: float | None = None,
) -> Evaluation:
    if not isfinite(price) or price <= 0:
        raise ValueError("Precio inválido.")
    for label, bars in (("1h", bars_1h), ("1d", bars_1d)):
        if len(bars) < MINIMUM_BARS:
            raise ValueError(
                f"Historial incompleto en {label}: {len(bars)} de {MINIMUM_BARS} velas."
            )
    hour = calculate_indicators(bars_1h)["indicators"]
    day = calculate_indicators(bars_1d)["indicators"]
    if not day["atr_14"] or not hour["atr_14"]:
        raise ValueError("Velas sin movimiento: no se puede medir el riesgo.")
    if abs(price / hour["close"] - 1) > 0.25:
        raise ValueError("El precio actual no concuerda con las velas.")

    regime_1h = classify_regime(bars_1h, hour)
    regime_1d = classify_regime(bars_1d, day)
    atr = day["atr_14"]
    stop = price - STOP_ATR * atr
    volume = (
        _clip(day["volume"] / day["volume_sma_20"] / 1.2)
        if day["volume_sma_20"] and day["volume"] else None
    )

    above_ema_200 = day["ema_200"] is not None and price > day["ema_200"]
    trend = (
        0.5 * (regime_1d == BULLISH)
        + 0.3 * (regime_1h == BULLISH)
        + 0.2 * above_ema_200
    )
    momentum = (
        0.4 * (day["macd_histogram"] > 0)
        + 0.3 * (hour["macd_histogram"] > 0)
        + 0.3 * (45 <= day["rsi_14"] <= 70)
    )
    far_target = price + TARGET_ATR * atr

    def candidate(strategy, reason, trend=trend, momentum=momentum, target=far_target):
        ratio = net_reward_risk(asset, price, stop, target) if stop > 0 else 0.0
        components = {
            "tendencia": trend,
            "momento": momentum,
            "volumen": volume,
            "beneficio_riesgo": _clip((ratio - 1) / 1.5),
            "contexto": None if context is None else _clip(context),
        }
        return Candidate(
            strategy, reason, target, ratio, components, weighted_score(components)
        )

    # `best` queda como referencia cuando ninguna estrategia da señal.
    signals: list[Candidate] = []
    if EXTREME in (regime_1h, regime_1d):
        best = candidate("ninguna", "Volatilidad extrema: no se abren posiciones.")
    elif regime_1d == BEARISH:
        best = candidate("ninguna", "Tendencia diaria bajista; no se opera en corto.")
    else:
        if regime_1d == BULLISH:
            best = candidate(
                "tendencia", "Tendencia alcista sin confirmación de MACD o de 1 hora."
            )
            if regime_1h != BEARISH and (
                day["macd_histogram"] > 0 or hour["macd_histogram"] > 0
            ):
                signals.append(candidate(
                    "tendencia",
                    "Tendencia diaria alcista con EMA 20 sobre EMA 50 y MACD a favor.",
                ))
        else:
            low_rsi = min(hour["rsi_14"], day["rsi_14"])
            near_support = _clip(1 - (price - day["support_20"]) / (2 * atr))
            rebound = {
                "trend": 0.5 * _clip((25 - day["adx_14"]) / 10) + 0.5 * near_support,
                "momentum": 0.7 * _clip((50 - low_rsi) / 20)
                + 0.3 * (hour["macd_histogram"] > 0),
                "target": day["resistance_20"],
            }
            best = candidate(
                "reversion", "Mercado lateral, lejos del soporte o sin RSI bajo.", **rebound
            )
            if price >= day["support_20"] and near_support > 0 and low_rsi < 40:
                signals.append(candidate(
                    "reversion", "Mercado lateral cerca del soporte con RSI bajo.", **rebound
                ))
        if above_ema_200:
            rise = (price - day["close"]) / atr
            if rise > IMPULSE_ATR:
                signals.append(candidate(
                    "impulso", f"Sube {rise:.1f} ATR desde el último cierre diario."
                ))
            if price > max(bar["high"] for bar in bars_1d[-BREAKOUT_DAYS:]):
                signals.append(candidate(
                    "ruptura", f"Supera el máximo de {BREAKOUT_DAYS} días."
                ))
            patterns = detect_patterns(bars_1h)[0]
            if patterns and regime_1h != BEARISH and day["macd_histogram"] > 0:
                signals.append(candidate(
                    "velas", f"Patrón de velas de 1 hora: {' y '.join(patterns)}."
                ))
    if signals:
        best = max(signals, key=lambda s: (s.tradable, s.score))

    closes = pd.Series(
        [bar["close"] for bar in bars_1d],
        index=[bar["timestamp"][:10] for bar in bars_1d],
    )
    return Evaluation(
        symbol=asset.symbol,
        price=price,
        regime_1h=regime_1h,
        regime_1d=regime_1d,
        strategy=best.strategy,
        signals=[signal.strategy for signal in signals],
        score=best.score,
        components=best.components,
        stop=stop,
        target=best.target,
        reward_risk=round(best.reward_risk, 2),
        setup_valid=bool(signals) and stop > 0,
        above_ema_200=above_ema_200,
        invalidated=regime_1d == BEARISH,
        reason=best.reason,
        returns=closes[~closes.index.duplicated()].pct_change().dropna().tail(90),
    )
