import pytest

from app.strategies.trend_momentum import generate_trend_momentum_signal


def analysis_with_indicators(**overrides):
    indicators = {
        "ema_9": 108.0,
        "ema_20": 106.0,
        "ema_50": 103.0,
        "ema_200": 98.0,
        "macd_histogram": 0.8,
        "rsi_14": 61.0,
        "adx_14": 30.0,
        "atr_14": 2.0,
        "volume_confirmed": True,
        "market_regime": "alcista",
        "close": 110.0,
    }
    indicators.update(overrides)
    return {
        "data_sufficient": True,
        "indicators": indicators,
    }


def test_trend_momentum_emits_explainable_long_signal():
    signal = generate_trend_momentum_signal(analysis_with_indicators())

    assert signal["direction"] == "long"
    assert signal["entry_price"] == 110
    assert signal["stop_loss"] == 106
    assert signal["take_profit"] == 116
    assert signal["risk_reward_ratio"] == pytest.approx(1.5)
    assert "volume_confirmed" in signal["passed_conditions"]
    assert signal["failed_conditions"] == []


def test_trend_momentum_rejects_overbought_market():
    signal = generate_trend_momentum_signal(
        analysis_with_indicators(rsi_14=75.0)
    )

    assert signal["direction"] == "none"
    assert "long:rsi_not_overbought" in signal["failed_conditions"]


def test_trend_momentum_rejects_insufficient_history():
    signal = generate_trend_momentum_signal(
        {"data_sufficient": False, "indicators": None}
    )

    assert signal["direction"] == "none"
    assert signal["failed_conditions"] == ["data_sufficient"]


def test_trend_momentum_emits_short_with_correct_protection_levels():
    signal = generate_trend_momentum_signal(
        analysis_with_indicators(
            ema_9=92.0,
            ema_20=94.0,
            ema_50=97.0,
            ema_200=102.0,
            macd_histogram=-0.8,
            rsi_14=39.0,
            market_regime="bajista",
            close=90.0,
        )
    )

    assert signal["direction"] == "short"
    assert signal["stop_loss"] == 94
    assert signal["take_profit"] == 84
