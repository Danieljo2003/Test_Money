from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TrendMomentumParameters:
    minimum_adx: float = 25.0
    maximum_long_rsi: float = 70.0
    minimum_short_rsi: float = 30.0
    stop_atr_multiple: float = 2.0
    target_atr_multiple: float = 3.0


def generate_trend_momentum_signal(
    analysis: dict[str, Any],
    parameters: TrendMomentumParameters | None = None,
) -> dict[str, Any]:
    parameters = parameters or TrendMomentumParameters()
    indicators = analysis.get("indicators")
    if not analysis.get("data_sufficient") or indicators is None:
        return {
            "strategy": "trend_momentum",
            "direction": "none",
            "reason": "Historial insuficiente para validar EMA200.",
            "failed_conditions": ["data_sufficient"],
        }

    required = (
        "ema_9",
        "ema_20",
        "ema_50",
        "ema_200",
        "macd_histogram",
        "rsi_14",
        "adx_14",
        "atr_14",
        "volume_confirmed",
    )
    missing = [key for key in required if indicators.get(key) is None]
    if missing:
        return {
            "strategy": "trend_momentum",
            "direction": "none",
            "reason": "Faltan indicadores para validar la señal.",
            "failed_conditions": [f"missing:{key}" for key in missing],
        }

    close = indicators.get("close")
    if close is None:
        close = analysis.get("close")
    if close is None or float(close) <= 0:
        return {
            "strategy": "trend_momentum",
            "direction": "none",
            "reason": "No hay precio de cierre válido.",
            "failed_conditions": ["close"],
        }

    common_conditions = {
        "adx_confirmed": indicators["adx_14"] >= parameters.minimum_adx,
        "volume_confirmed": indicators["volume_confirmed"] is True,
    }
    long_conditions = {
        "regime_bullish": indicators.get("market_regime") == "alcista",
        "ema_alignment": (
            close
            > indicators["ema_9"]
            > indicators["ema_20"]
            > indicators["ema_50"]
            > indicators["ema_200"]
        ),
        "macd_positive": indicators["macd_histogram"] > 0,
        "rsi_not_overbought": (
            50 <= indicators["rsi_14"] < parameters.maximum_long_rsi
        ),
        **common_conditions,
    }
    short_conditions = {
        "regime_bearish": indicators.get("market_regime") == "bajista",
        "ema_alignment": (
            close
            < indicators["ema_9"]
            < indicators["ema_20"]
            < indicators["ema_50"]
            < indicators["ema_200"]
        ),
        "macd_negative": indicators["macd_histogram"] < 0,
        "rsi_not_oversold": (
            parameters.minimum_short_rsi < indicators["rsi_14"] <= 50
        ),
        **common_conditions,
    }

    direction: str | None = None
    conditions: dict[str, bool] = {}
    if all(long_conditions.values()):
        direction, conditions = "long", long_conditions
    elif all(short_conditions.values()):
        direction, conditions = "short", short_conditions
    else:
        failed_conditions = [
            f"long:{name}"
            for name, passed in long_conditions.items()
            if not passed
        ] + [
            f"short:{name}"
            for name, passed in short_conditions.items()
            if not passed
        ]
        return {
            "strategy": "trend_momentum",
            "direction": "none",
            "reason": "No se cumplen todas las confirmaciones de la estrategia.",
            "failed_conditions": failed_conditions,
        }

    entry = float(close)
    atr = float(indicators["atr_14"])
    if atr <= 0:
        return {
            "strategy": "trend_momentum",
            "direction": "none",
            "reason": "ATR no válido para calcular stop y objetivo.",
            "failed_conditions": ["atr_positive"],
        }
    stop_distance = atr * parameters.stop_atr_multiple
    target_distance = atr * parameters.target_atr_multiple
    is_long = direction == "long"
    return {
        "strategy": "trend_momentum",
        "direction": direction,
        "reason": "Confirmaciones de tendencia, momentum y volumen satisfechas.",
        "entry_price": entry,
        "stop_loss": entry - stop_distance if is_long else entry + stop_distance,
        "take_profit": entry + target_distance if is_long else entry - target_distance,
        "risk_reward_ratio": target_distance / stop_distance,
        "atr": atr,
        "passed_conditions": [name for name, passed in conditions.items() if passed],
        "failed_conditions": [],
    }
