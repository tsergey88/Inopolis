"""Загрузка и выполнение выгруженных моделей.

Модуль не зависит от scikit-learn: для работы модели достаточно
numpy и onnxruntime. Его использует API, и так же модель может выполняться
в стороннем приложении.

При загрузке каждая модель проверяется дважды:
1. контрольная сумма файла совпадает с записанной при выгрузке;
2. на контрольных примерах модель дает те же ответы, что при обучении.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import onnxruntime as ort
from numpy.typing import ArrayLike

from src.config import PROJECT_ROOT

MODELS_DIR = PROJECT_ROOT / "models"
CARD_NAME = "model_card.json"
# Допустимое расхождение на контрольных примерах, градусы.
CHECK_TOLERANCE = 1e-6


class ModelCheckError(RuntimeError):
    """Модель не прошла проверку при загрузке."""


def file_sha256(path: Path) -> str:
    """Контрольная сумма файла."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class OnnxPredictor:
    """Модель в формате ONNX с фиксированным порядком признаков."""

    def __init__(self, path: Path, features: Sequence[str]) -> None:
        self.path = Path(path)
        self.features = list(features)
        self._session = ort.InferenceSession(str(self.path), providers=["CPUExecutionProvider"])
        self._input_name = self._session.get_inputs()[0].name

    def predict(self, X: ArrayLike) -> np.ndarray:
        """Прогноз для таблицы признаков: строки это отсчеты, столбцы в порядке features."""
        array = np.asarray(X, dtype=np.float64)
        if array.ndim == 1:
            array = array.reshape(1, -1)
        if array.shape[1] != len(self.features):
            raise ValueError(
                f"Ожидается признаков: {len(self.features)}, получено: {array.shape[1]}"
            )
        return self._session.run(None, {self._input_name: array})[0].ravel()

    def predict_one(self, values: Mapping[str, float]) -> float:
        """Прогноз для одного отсчета, заданного словарем признак -> значение."""
        missing = [name for name in self.features if name not in values]
        if missing:
            raise ValueError(f"Не хватает признаков: {missing}")
        row = [float(values[name]) for name in self.features]
        return float(self.predict(row)[0])


def load_card(models_dir: Path = MODELS_DIR) -> dict:
    """Читает описание выгруженных моделей."""
    return json.loads((models_dir / CARD_NAME).read_text(encoding="utf-8"))


def load_model(name: str, models_dir: Path = MODELS_DIR, check: bool = True) -> OnnxPredictor:
    """Загружает модель по имени и проверяет ее."""
    card = load_card(models_dir)
    if name not in card["models"]:
        raise KeyError(f"Модель {name} не описана в {CARD_NAME}")
    entry = card["models"][name]
    path = models_dir / entry["onnx_file"]

    if check and file_sha256(path) != entry["onnx_sha256"]:
        raise ModelCheckError(f"Файл {path.name} изменен: контрольная сумма не совпадает")

    predictor = OnnxPredictor(path, entry["features"])
    if check:
        samples = entry["control_samples"]
        actual = predictor.predict(samples["inputs"])
        difference = float(np.abs(actual - np.asarray(samples["outputs"])).max())
        if difference > CHECK_TOLERANCE:
            raise ModelCheckError(
                f"Модель {name} расходится с контрольными примерами на {difference:.3g} °C"
            )
    return predictor


def load_models(models_dir: Path = MODELS_DIR, check: bool = True) -> dict[str, OnnxPredictor]:
    """Загружает все модели, описанные в карточке."""
    card = load_card(models_dir)
    return {name: load_model(name, models_dir, check) for name in card["models"]}
