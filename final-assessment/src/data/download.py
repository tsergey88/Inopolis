"""Загрузка датасета Electric Motor Temperature с Kaggle в data/raw.

Нужен аккаунт Kaggle: переменные KAGGLE_USERNAME и KAGGLE_KEY в файле .env
или файл ~/.kaggle/kaggle.json.
Запуск: python -m src.data.download
"""

from __future__ import annotations

import shutil
from pathlib import Path

from src.config import RAW_DATA_DIR

DATASET = "wkirgsn/electric-motor-temperature"
FILE_NAME = "measures_v2.csv"


def download(target_dir: Path = RAW_DATA_DIR) -> Path:
    """Скачивает файл датасета и кладет его в target_dir."""
    import kagglehub

    target = target_dir / FILE_NAME
    if target.exists():
        print(f"Файл уже есть: {target}")
        return target

    cache_dir = Path(kagglehub.dataset_download(DATASET))
    source = cache_dir / FILE_NAME
    if not source.exists():
        raise FileNotFoundError(f"В датасете не найден файл {FILE_NAME}")

    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    print(f"Датасет сохранен: {target}")
    return target


if __name__ == "__main__":
    download()
