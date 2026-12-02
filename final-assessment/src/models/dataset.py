"""Обучающая выборка: чтение слоя признаков и разбиение по сессиям."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg

from src.config import PROJECT_ROOT, STATOR_TARGETS
from src.db import read_table_fast
from src.features.build import INSTANT_FEATURES, feature_names

SPLIT_PATH = PROJECT_ROOT / "models" / "split.json"

# Наборы признаков для экспериментов.
FEATURE_SETS: dict[str, list[str]] = {
    # только мгновенные значения сигналов
    "instant": list(INSTANT_FEATURES),
    # мгновенные значения и скользящие средние
    "ewma": feature_names(),
    # то же и температуры статора, которые в автомобиле измеряются
    "ewma_stator": feature_names() + list(STATOR_TARGETS),
}


def load_features(conn: psycopg.Connection) -> pd.DataFrame:
    """Читает слой features целиком, строки упорядочены по сессии и времени."""
    return read_table_fast(
        conn, "SELECT * FROM features.motor_features ORDER BY profile_id, step"
    )


def make_split(
    session_stats: pd.DataFrame, test_fraction: float = 0.2, seed: int = 42
) -> dict[str, list[int]]:
    """Делит сессии на обучающие и тестовые.

    Делить нужно именно сессии: соседние строки одной записи почти одинаковы,
    и случайное разбиение по строкам завысило бы качество.

    Сессии делятся на три группы по максимальной температуре ротора, и из
    каждой группы в тест попадает одна и та же доля. Так в обеих частях есть
    и холодные, и горячие записи.

    session_stats: таблица со столбцами profile_id и pm_max.
    """
    rng = np.random.default_rng(seed)
    stats = session_stats.sort_values("profile_id").reset_index(drop=True)
    groups = pd.qcut(stats["pm_max"], q=3, labels=False, duplicates="drop")

    test: list[int] = []
    for _, members in stats.groupby(groups):
        ids = members["profile_id"].to_numpy()
        n_test = max(1, round(len(ids) * test_fraction))
        test.extend(int(i) for i in rng.choice(ids, size=n_test, replace=False))

    test_set = set(test)
    train = [int(i) for i in stats["profile_id"] if int(i) not in test_set]
    return {"train": sorted(train), "test": sorted(test)}


def save_split(split: dict[str, list[int]], path: Path = SPLIT_PATH) -> None:
    """Сохраняет разбиение, чтобы все эксперименты использовали одно и то же."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(split, indent=2) + "\n", encoding="utf-8")


def load_split(path: Path = SPLIT_PATH) -> dict[str, list[int]]:
    """Читает сохраненное разбиение."""
    return json.loads(path.read_text(encoding="utf-8"))


def apply_split(
    data: pd.DataFrame, split: dict[str, list[int]]
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Возвращает обучающую и тестовую части таблицы."""
    train = data[data["profile_id"].isin(split["train"])]
    test = data[data["profile_id"].isin(split["test"])]
    return train, test
