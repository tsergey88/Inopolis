"""Метрики качества для оценки температуры."""

from __future__ import annotations

from typing import Sequence

import numpy as np
import pandas as pd
from numpy.typing import ArrayLike


def regression_metrics(y_true: ArrayLike, y_pred: ArrayLike) -> dict[str, float]:
    """Основные метрики регрессии, все ошибки в градусах.

    mae  - средняя абсолютная ошибка
    rmse - корень из средней квадратичной ошибки, сильнее штрафует большие промахи
    p95  - ошибка, которая не превышается в 95 % случаев
    max  - наибольшая ошибка
    r2   - доля объясненной дисперсии
    bias - средняя ошибка со знаком: плюс означает завышение
    """
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    error = y_pred - y_true
    abs_error = np.abs(error)
    total = float(np.sum((y_true - y_true.mean()) ** 2))
    return {
        "mae": float(abs_error.mean()),
        "rmse": float(np.sqrt(np.mean(error**2))),
        "p95": float(np.percentile(abs_error, 95)),
        "max": float(abs_error.max()),
        "r2": float(1.0 - np.sum(error**2) / total) if total > 0 else float("nan"),
        "bias": float(error.mean()),
    }


def metrics_by_session(profile_id: ArrayLike, y_true: ArrayLike, y_pred: ArrayLike) -> pd.DataFrame:
    """Метрики отдельно по каждой сессии записи.

    Сессия это независимая единица наблюдения, поэтому статистические
    сравнения моделей делаются по этой таблице, а не по строкам.
    """
    frame = pd.DataFrame(
        {"profile_id": np.asarray(profile_id), "y": np.asarray(y_true), "p": np.asarray(y_pred)}
    )
    rows = []
    for session, part in frame.groupby("profile_id"):
        row = {"profile_id": int(session), "rows": len(part)}
        row.update(regression_metrics(part["y"], part["p"]))
        rows.append(row)
    return pd.DataFrame(rows).set_index("profile_id")


def metrics_by_range(y_true: ArrayLike, y_pred: ArrayLike, edges: Sequence[float]) -> pd.DataFrame:
    """Метрики по диапазонам истинной температуры."""
    y_true = np.asarray(y_true, dtype=float)
    y_pred = np.asarray(y_pred, dtype=float)
    bins = pd.cut(y_true, edges)
    rows = []
    for interval in bins.categories:
        mask = np.asarray(bins == interval)
        if not mask.any():
            continue
        abs_error = np.abs(y_pred[mask] - y_true[mask])
        rows.append(
            {
                "range": str(interval),
                "rows": int(mask.sum()),
                "mae": float(abs_error.mean()),
                "p95": float(np.percentile(abs_error, 95)),
                "bias": float((y_pred[mask] - y_true[mask]).mean()),
            }
        )
    return pd.DataFrame(rows).set_index("range")
