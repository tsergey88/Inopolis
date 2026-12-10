"""Обучение и выгрузка финальных моделей.

Запуск:
    python -m src.models.train

Скрипт читает слой признаков из PostgreSQL, обучает модели на обучающих
сессиях, оценивает их на тестовых и сохраняет в папку models:
    <имя>.onnx        - модель в переносимом формате
    model_card.json   - описание: признаки, параметры, метрики, контрольные примеры
    runtime.txt       - версии Python и библиотек, нужных для выполнения моделей

Результат воспроизводим: при тех же данных и разбиении получаются те же модели.
"""

from __future__ import annotations

import json
import platform
from importlib.metadata import version
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.base import RegressorMixin
from skl2onnx import to_onnx

from src.config import SAMPLE_PERIOD_S, STATOR_TARGETS, TARGET_ROTOR
from src.db import connect
from src.features.build import TIME_CONSTANTS_S
from src.models.dataset import FEATURE_SETS, apply_split, load_features, load_split
from src.models.experiments import N_SPLITS, THIN_EVERY, build_model, oof_predictions, thin, tune
from src.models.metrics import regression_metrics
from src.models.runtime import (
    CARD_NAME,
    CHECK_TOLERANCE,
    MODELS_DIR,
    OnnxPredictor,
    file_sha256,
)
from src.models.sensor_check import (
    CHECK_WINDOW_S,
    FALSE_ALARM_RATE,
    RESIDUAL_TAU_S,
    calibrate_threshold,
    window_peaks,
)

N_CONTROL_SAMPLES = 16


def model_specs() -> dict[str, dict[str, Any]]:
    """Какие модели обучаются: цель, признаки и алгоритм каждой."""
    specs: dict[str, dict[str, Any]] = {
        "rotor_pm": {
            "title": "Оценка температуры ротора",
            "target": TARGET_ROTOR,
            "features": FEATURE_SETS["ewma_stator"],
            "algorithm": "ridge",
        },
        "rotor_pm_fallback": {
            "title": "Оценка температуры ротора без датчиков статора (резервная)",
            "target": TARGET_ROTOR,
            "features": FEATURE_SETS["ewma"],
            "algorithm": "ridge",
        },
        "baseline_v0": {
            "title": "Базовая модель для A/B-сравнения",
            "target": TARGET_ROTOR,
            "features": FEATURE_SETS["instant"],
            "algorithm": "linear",
        },
    }
    for sensor in STATOR_TARGETS:
        others = [name for name in STATOR_TARGETS if name != sensor]
        specs[f"check_{sensor}"] = {
            "title": f"Проверка датчика {sensor} по двум другим датчикам статора",
            "target": sensor,
            "features": FEATURE_SETS["ewma"] + others,
            "algorithm": "ridge",
            "sensor_check": True,
        }
    return specs


def export_onnx(model: RegressorMixin, n_features: int, path: Path) -> None:
    """Сохраняет обученную модель в формате ONNX со входом двойной точности."""
    sample = np.zeros((1, n_features), dtype=np.float64)
    onnx_model = to_onnx(model, sample)
    path.write_bytes(onnx_model.SerializeToString())


def runtime_versions() -> dict[str, str]:
    """Версии, с которыми модели обучены и проверены."""
    return {
        "python": platform.python_version(),
        "numpy": version("numpy"),
        "onnxruntime": version("onnxruntime"),
        "scikit-learn": version("scikit-learn"),
        "skl2onnx": version("skl2onnx"),
        "onnx": version("onnx"),
    }


def _control_samples(
    test: pd.DataFrame, features: list[str], model: RegressorMixin
) -> dict[str, list]:
    """Несколько строк теста с ответами модели: по ним проверяется загрузка."""
    index = np.linspace(0, len(test) - 1, N_CONTROL_SAMPLES).astype(int)
    inputs = test[features].iloc[index]
    return {
        "inputs": inputs.to_numpy(dtype=float).tolist(),
        "outputs": [float(value) for value in model.predict(inputs)],
    }


def _check_threshold(
    frame: pd.DataFrame, target: str, prediction: np.ndarray, window_s: float
) -> float:
    """Порог срабатывания проверки датчика по исправным обучающим сессиям.

    Порог калибруется на прореженной выборке, а сервис проверяет датчик на
    полной частоте. Доля ложных срабатываний с этим порогом проверена в
    ноутбуке 04 на тестовых сессиях на полной частоте: 0,028 при цели 0,05.
    """
    frame = frame.assign(_prediction=prediction)
    peaks = [
        window_peaks(part[target], part["_prediction"], part["t_s"], window_s)
        for _, part in frame.groupby("profile_id")
    ]
    return calibrate_threshold(np.concatenate(peaks), FALSE_ALARM_RATE)


def _train_model(
    name: str,
    spec: dict[str, Any],
    train: pd.DataFrame,
    test: pd.DataFrame,
    models_dir: Path,
    n_splits: int,
    window_s: float,
    n_jobs: int,
) -> dict[str, Any]:
    """Обучает и выгружает одну модель, возвращает ее запись для карточки."""
    features, target = spec["features"], spec["target"]
    groups = train["profile_id"]
    params: dict[str, Any] = {}
    if spec["algorithm"] == "ridge":
        params, _ = tune(
            "ridge", train[features], train[target], groups, n_splits=n_splits, n_jobs=n_jobs
        )
    model = build_model(spec["algorithm"], **params)
    cv_prediction = oof_predictions(
        model, train[features], train[target], groups, n_splits=n_splits, n_jobs=n_jobs
    )
    model.fit(train[features], train[target])

    path = models_dir / f"{name}.onnx"
    export_onnx(model, len(features), path)
    test_prediction = OnnxPredictor(path, features).predict(test[features])
    export_error = float(np.abs(test_prediction - model.predict(test[features])).max())
    if export_error > CHECK_TOLERANCE:
        raise RuntimeError(
            f"Модель {name}: после выгрузки ответы расходятся на {export_error:.3g} °C"
        )

    entry: dict[str, Any] = {
        "title": spec["title"],
        "target": target,
        "algorithm": spec["algorithm"],
        "params": params,
        "features": features,
        "cv_metrics": regression_metrics(train[target], cv_prediction),
        "test_metrics": regression_metrics(test[target], test_prediction),
        "onnx_file": path.name,
        "onnx_sha256": file_sha256(path),
        "export_max_difference": export_error,
        "control_samples": _control_samples(test, features, model),
    }
    if spec.get("sensor_check"):
        entry["sensor_check"] = {
            "alarm_threshold_c": _check_threshold(train, target, cv_prediction, window_s),
            "residual_tau_s": RESIDUAL_TAU_S,
            "window_s": window_s,
            "target_false_alarm_rate": FALSE_ALARM_RATE,
        }
    return entry


def _write_artifacts(card: dict[str, Any], models_dir: Path) -> None:
    """Записывает карточку моделей и файл версий для их выполнения."""
    (models_dir / CARD_NAME).write_text(
        json.dumps(card, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    versions = card["versions"]
    (models_dir / "runtime.txt").write_text(
        "# Версии для выполнения выгруженных моделей.\n"
        f"# Python {versions['python']}\n"
        f"numpy=={versions['numpy']}\n"
        f"onnxruntime=={versions['onnxruntime']}\n",
        encoding="utf-8",
    )


def train_all(
    data: pd.DataFrame,
    split: dict[str, list[int]],
    models_dir: Path = MODELS_DIR,
    thin_every: int = THIN_EVERY,
    n_splits: int = N_SPLITS,
    window_s: float = CHECK_WINDOW_S,
    n_jobs: int = -1,
    verbose: bool = True,
) -> dict[str, Any]:
    """Обучает все модели, выгружает их и возвращает описание."""
    models_dir.mkdir(parents=True, exist_ok=True)
    train_full, test = apply_split(data, split)
    train = thin(train_full, thin_every)

    card: dict[str, Any] = {
        "time_constants_s": list(TIME_CONSTANTS_S),
        "sample_period_s": SAMPLE_PERIOD_S,
        "train_sessions": split["train"],
        "test_sessions": split["test"],
        "check_tolerance": CHECK_TOLERANCE,
        "versions": runtime_versions(),
        "models": {},
    }
    for name, spec in model_specs().items():
        entry = _train_model(name, spec, train, test, models_dir, n_splits, window_s, n_jobs)
        card["models"][name] = entry
        if verbose:
            metrics = entry["test_metrics"]
            print(
                f"{name}: тест MAE {metrics['mae']:.2f} °C, p95 {metrics['p95']:.2f} °C, "
                f"расхождение после выгрузки {entry['export_max_difference']:.1e}"
            )

    _write_artifacts(card, models_dir)
    return card


def main() -> None:
    with connect() as conn:
        data = load_features(conn)
    train_all(data, load_split())


if __name__ == "__main__":
    main()
