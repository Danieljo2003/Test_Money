from collections.abc import Sequence
from datetime import datetime, timezone
from math import isfinite
from typing import Any

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    brier_score_loss,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler


FEATURE_COLUMNS = (
    "return_1",
    "momentum_5",
    "momentum_20",
    "rsi_14",
    "macd_histogram_pct",
    "ema_20_distance",
    "ema_50_distance",
    "atr_14_pct",
    "adx_14",
    "volume_ratio_20",
    "realized_volatility_20",
)


def _validated_frame(bars: Sequence[dict[str, Any]]) -> pd.DataFrame:
    if not bars:
        raise ValueError("No hay barras para entrenar el modelo")
    frame = pd.DataFrame(bars)
    required = {"timestamp", "high", "low", "close", "volume"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"Faltan campos de barras: {', '.join(sorted(missing))}")
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, errors="coerce")
    for column in ("high", "low", "close", "volume"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    if frame[list(required)].isna().any().any():
        raise ValueError("Las barras contienen timestamps o precios inválidos")
    if (
        (frame["high"] < frame["low"]).any()
        or (frame["close"] <= 0).any()
        or (frame["volume"] < 0).any()
    ):
        raise ValueError("Las barras contienen valores OHLCV fuera de rango")
    frame = frame.sort_values("timestamp").reset_index(drop=True)
    if frame["timestamp"].duplicated().any():
        raise ValueError("Hay timestamps duplicados en las barras")
    return frame


def _feature_and_label_rows(
    frame: pd.DataFrame,
    *,
    horizon: int,
    target_atr_multiple: float,
    stop_atr_multiple: float,
) -> tuple[pd.DataFrame, pd.Series, pd.Series, pd.Series, pd.DataFrame]:
    close = frame["close"]
    high = frame["high"]
    low = frame["low"]
    volume = frame["volume"]
    ema_9 = close.ewm(span=9, adjust=False, min_periods=9).mean()
    ema_20 = close.ewm(span=20, adjust=False, min_periods=20).mean()
    ema_50 = close.ewm(span=50, adjust=False, min_periods=50).mean()
    ema_12 = close.ewm(span=12, adjust=False, min_periods=12).mean()
    ema_26 = close.ewm(span=26, adjust=False, min_periods=26).mean()
    macd = ema_12 - ema_26
    macd_signal = macd.ewm(span=9, adjust=False, min_periods=9).mean()
    delta = close.diff()
    gains = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    losses = -delta.clip(upper=0).ewm(
        alpha=1 / 14,
        adjust=False,
        min_periods=14,
    ).mean()
    rsi = 100 - 100 / (1 + gains.div(losses.replace(0, np.nan)))
    rsi = rsi.mask((losses == 0) & (gains > 0), 100)
    rsi = rsi.mask((losses == 0) & (gains == 0), 50)
    previous_close = close.shift(1)
    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    up_move = high.diff()
    down_move = -low.diff()
    positive_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    negative_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    smoothed_tr = true_range.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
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
    adx = dx.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    log_returns = np.log(close).diff()
    features = pd.DataFrame(
        {
            "return_1": close.pct_change(),
            "momentum_5": close.pct_change(5),
            "momentum_20": close.pct_change(20),
            "rsi_14": rsi / 100,
            "macd_histogram_pct": (macd - macd_signal) / close,
            "ema_20_distance": close / ema_20 - 1,
            "ema_50_distance": close / ema_50 - 1,
            "atr_14_pct": atr / close,
            "adx_14": adx / 100,
            "volume_ratio_20": volume / volume.rolling(20, min_periods=20).mean(),
            "realized_volatility_20": log_returns.rolling(
                20,
                min_periods=20,
            ).std(ddof=0),
        }
    )

    labels: list[int] = []
    sample_indexes: list[int] = []
    sample_times: list[datetime] = []
    for index in range(200, len(frame) - horizon):
        atr_value = atr.iloc[index]
        if pd.isna(atr_value) or atr_value <= 0:
            continue
        entry = close.iloc[index]
        target = entry + target_atr_multiple * atr_value
        stop = entry - stop_atr_multiple * atr_value
        label = 0
        for future_index in range(index + 1, index + horizon + 1):
            hit_target = high.iloc[future_index] >= target
            hit_stop = low.iloc[future_index] <= stop
            if hit_target or hit_stop:
                label = int(hit_target and not hit_stop)
                break
        sample_indexes.append(index)
        sample_times.append(frame["timestamp"].iloc[index].to_pydatetime())
        labels.append(label)

    latest_feature_row = features.loc[[len(frame) - 1], FEATURE_COLUMNS].copy()
    latest_feature_row = latest_feature_row.replace([np.inf, -np.inf], np.nan)
    if latest_feature_row.isna().any().any():
        raise ValueError("No hay suficientes datos válidos para inferir la última barra")

    sample_features = features.loc[sample_indexes, FEATURE_COLUMNS].copy()
    sample_features = sample_features.replace([np.inf, -np.inf], np.nan)
    valid_rows = sample_features.notna().all(axis=1)
    sample_features = sample_features.loc[valid_rows]
    label_series = pd.Series(labels, index=sample_indexes, dtype=int).loc[
        sample_features.index
    ]
    index_series = pd.Series(sample_features.index, index=sample_features.index)
    time_series = pd.Series(sample_times, index=sample_indexes).loc[
        sample_features.index
    ]
    return sample_features, label_series, index_series, time_series, latest_feature_row


def train_calibrated_walk_forward_model(
    bars: Sequence[dict[str, Any]],
    *,
    horizon: int = 10,
    target_atr_multiple: float = 1.5,
    stop_atr_multiple: float = 1.0,
    train_fraction: float = 0.7,
) -> dict[str, Any]:
    if not isinstance(horizon, int) or not 1 <= horizon <= 30:
        raise ValueError("horizon debe ser un entero entre 1 y 30")
    if (
        not isfinite(target_atr_multiple)
        or not isfinite(stop_atr_multiple)
        or target_atr_multiple <= 0
        or stop_atr_multiple <= 0
    ):
        raise ValueError("Múltiplos ATR deben ser positivos")
    if not isfinite(train_fraction) or not 0.5 <= train_fraction <= 0.9:
        raise ValueError("train_fraction debe estar entre 0.5 y 0.9")

    frame = _validated_frame(bars)
    features, labels, bar_indexes, timestamps, latest_features = _feature_and_label_rows(
        frame,
        horizon=horizon,
        target_atr_multiple=target_atr_multiple,
        stop_atr_multiple=stop_atr_multiple,
    )
    split_index = int(len(frame) * train_fraction)
    train_mask = bar_indexes + horizon < split_index
    test_mask = bar_indexes >= split_index
    x_train, y_train = features.loc[train_mask], labels.loc[train_mask]
    x_test, y_test = features.loc[test_mask], labels.loc[test_mask]
    if len(x_train) < 180 or len(x_test) < 30:
        raise ValueError(
            "No hay suficientes muestras después del calentamiento, "
            "horizonte y purga temporal (se requieren 180 train y 30 test)"
        )
    if y_test.nunique() != 2:
        raise ValueError(
            "El periodo de prueba debe contener ambas clases; "
            "no se reportan métricas con una sola clase"
        )

    calibration_position = int(len(x_train) * 0.7)
    if calibration_position >= len(x_train):
        raise ValueError("No hay suficientes muestras para calibración temporal")
    calibration_start_bar = int(bar_indexes.loc[x_train.index[calibration_position]])
    base_train_mask = bar_indexes.loc[x_train.index] + horizon < calibration_start_bar
    calibration_mask = bar_indexes.loc[x_train.index] >= calibration_start_bar
    x_base, y_base = (
        x_train.loc[base_train_mask],
        y_train.loc[base_train_mask],
    )
    x_calibration = x_train.loc[calibration_mask]
    y_calibration = y_train.loc[calibration_mask]
    if (
        len(x_base) < 100
        or len(x_calibration) < 30
        or y_base.nunique() != 2
        or y_calibration.nunique() != 2
    ):
        raise ValueError(
            "No hay suficientes muestras y ambas clases en los periodos "
            "cronológicos de ajuste/calibración"
        )

    estimator = make_pipeline(
        StandardScaler(),
        LogisticRegression(max_iter=2000, class_weight="balanced", random_state=17),
    )
    estimator.fit(x_base, y_base)

    def logits(probabilities: np.ndarray) -> np.ndarray:
        clipped = np.clip(probabilities, 1e-6, 1 - 1e-6)
        return np.log(clipped / (1 - clipped)).reshape(-1, 1)

    calibration_scores = estimator.predict_proba(x_calibration)[:, 1]
    probability_calibrator = LogisticRegression(max_iter=1000)
    probability_calibrator.fit(logits(calibration_scores), y_calibration)
    raw_test_probabilities = estimator.predict_proba(x_test)[:, 1]
    probabilities = probability_calibrator.predict_proba(
        logits(raw_test_probabilities)
    )[:, 1]
    predictions = (probabilities >= 0.5).astype(int)
    test_times = timestamps.loc[x_test.index]
    metrics = {
        "sample_count": int(len(y_test)),
        "positive_rate": round(float(y_test.mean()), 6),
        "brier_score": round(float(brier_score_loss(y_test, probabilities)), 6),
        "roc_auc": round(float(roc_auc_score(y_test, probabilities)), 6),
        "accuracy_at_0_5": round(float(accuracy_score(y_test, predictions)), 6),
        "precision_at_0_5": round(
            float(precision_score(y_test, predictions, zero_division=0)),
            6,
        ),
        "recall_at_0_5": round(
            float(recall_score(y_test, predictions, zero_division=0)),
            6,
        ),
    }

    latest_raw_probability = estimator.predict_proba(latest_features)[:, 1]
    latest_probability = float(
        probability_calibrator.predict_proba(logits(latest_raw_probability))[0, 1]
    )
    return {
        "model": "chronologically_calibrated_logistic_regression",
        "model_version": "calibrated-logistic-v1",
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "target": "long target (+ATR multiple) before stop (-ATR multiple)",
        "horizon_bars": horizon,
        "target_atr_multiple": target_atr_multiple,
        "stop_atr_multiple": stop_atr_multiple,
        "features": list(FEATURE_COLUMNS),
        "data": {
            "bars": len(frame),
            "latest_feature_timestamp": frame["timestamp"].iloc[-1].isoformat(),
            "train_samples": int(len(y_train)),
            "base_fit_samples": int(len(y_base)),
            "calibration_samples": int(len(y_calibration)),
            "test_samples": int(len(y_test)),
            "purged_boundary_samples": int(
                max(0, ((bar_indexes < split_index) & ~train_mask).sum())
            ),
            "train_end": timestamps.loc[x_train.index[-1]].isoformat(),
            "test_start": test_times.iloc[0].isoformat(),
            "test_end": test_times.iloc[-1].isoformat(),
        },
        "out_of_sample_metrics": metrics,
        "latest_calibrated_probability": round(latest_probability, 6),
        "calibration_method": "Platt sigmoid fitted on a later purged time block",
        "warning": (
            "Probabilidad experimental, no promesa de rentabilidad ni señal "
            "de compra. No incorpora noticias ni puede enviar órdenes."
        ),
    }
