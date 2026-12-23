import asyncio
import math
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.main import app
from app.ml.predictor import train_calibrated_walk_forward_model


def oscillating_bars(count: int):
    start = datetime(2023, 1, 1, tzinfo=timezone.utc)
    bars = []
    for index in range(count):
        close = 100 + 10 * math.sin(index / 15) + 0.01 * index
        bars.append(
            {
                "timestamp": start + timedelta(days=index),
                "open": close,
                "high": close + 1.2,
                "low": close - 1.2,
                "close": close,
                "volume": 1000 + (index % 17) * 20,
            }
        )
    return bars


def test_model_uses_purged_chronological_holdout_and_calibrated_probability():
    result = train_calibrated_walk_forward_model(
        oscillating_bars(1200),
        horizon=10,
        train_fraction=0.7,
    )

    assert result["model"] == "chronologically_calibrated_logistic_regression"
    assert result["latest_calibrated_probability"] is not None
    assert 0 <= result["latest_calibrated_probability"] <= 1
    assert result["data"]["train_samples"] >= 180
    assert result["data"]["base_fit_samples"] >= 100
    assert result["data"]["calibration_samples"] >= 30
    assert result["data"]["test_samples"] >= 30
    assert result["data"]["train_end"] < result["data"]["test_start"]
    assert result["data"]["purged_boundary_samples"] >= 10
    assert "brier_score" in result["out_of_sample_metrics"]
    assert "No incorpora noticias" in result["warning"]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"horizon": 0}, "horizon"),
        ({"target_atr_multiple": 0}, "Múltiplos ATR"),
        ({"train_fraction": 0.95}, "train_fraction"),
    ],
)
def test_model_rejects_invalid_configuration(kwargs, message):
    with pytest.raises(ValueError, match=message):
        train_calibrated_walk_forward_model(oscillating_bars(500), **kwargs)


def test_model_rejects_insufficient_history_without_returning_fake_probability():
    with pytest.raises(ValueError, match="No hay suficientes muestras"):
        train_calibrated_walk_forward_model(oscillating_bars(300))


def test_ml_api_returns_oos_model_report_without_side_effects(
    mocker,
    authenticated_api_headers,
):
    mock_client = mocker.patch("app.main.AlpacaPaperClient")
    mock_client.return_value.get_historical_bars.return_value = {
        "symbol": "SPY",
        "timeframe": "1Day",
        "feed": "iex",
        "bars": oscillating_bars(400),
    }
    mock_training = mocker.patch(
        "app.main.train_calibrated_walk_forward_model",
        return_value={
            "model": "chronologically_calibrated_logistic_regression",
            "latest_calibrated_probability": 0.42,
            "warning": "Experimental only",
        },
    )

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers=authenticated_api_headers,
        ) as client:
            return await client.get("/api/ml/train/SPY?days=365&horizon=5")

    response = asyncio.run(request())

    assert response.status_code == 200
    assert response.json()["latest_calibrated_probability"] == 0.42
    mock_training.assert_called_once()
    mock_client.return_value.get_historical_bars.assert_called_once()
