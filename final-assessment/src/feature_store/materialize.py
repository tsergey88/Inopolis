"""Полное обновление хранилища признаков.

Запуск:
    python -m src.feature_store.materialize

Шаги:
1. Создаются таблицы и функции, обновляется реестр признаков.
2. Свойства марок магнитов собираются из каталогов двух производителей и сверяются.
3. Выбирается температурный класс магнитов (по допущению, см. magnets.select_series).
4. История признаков заполняется SQL-функциями из слоя features.
5. Последние значения переносятся в Redis.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd
import psycopg
import redis

from src.config import get_redis_url
from src.db import connect, read_frame
from src.feature_store import magnets, offline, online
from src.models.dataset import SPLIT_PATH, load_split
from src.utils.timing import Stopwatch


def observed_rotor_max(conn: psycopg.Connection, split_path: Path = SPLIT_PATH) -> float:
    """Наибольшая температура ротора в обучающих сессиях.

    Тестовые сессии не используются, чтобы допущение о классе магнитов не
    опиралось на данные проверки. Если разбиения еще нет, берутся все сессии.
    """
    sessions = read_frame(conn, "SELECT profile_id, pm_max FROM enriched.sessions")
    if split_path.exists():
        sessions = sessions[sessions["profile_id"].isin(load_split(split_path)["train"])]
    observed = sessions["pm_max"].max()
    if pd.isna(observed):
        raise RuntimeError("В слое enriched.sessions нет температуры ротора: сначала запустите ETL")
    return float(observed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Обновление хранилища признаков")
    parser.add_argument(
        "--no-network", action="store_true", help="не скачивать каталоги, взять сохраненный файл"
    )
    parser.add_argument(
        "--step", type=float, default=offline.DEFAULT_STEP_S, help="шаг сетки времени, с"
    )
    args = parser.parse_args()

    with connect() as conn:
        offline.init_store(conn)
        grades = magnets.collect(use_network=not args.no_network)
        summary, conflicts = magnets.consensus(grades)
        magnets.save_to_db(conn, grades, summary)
        print(f"Каталоги магнитов: {len(grades)} марок, {len(summary)} классов")
        if not conflicts.empty:
            print(
                "Источники расходятся больше допуска по классам: " + ", ".join(conflicts["series"])
            )

        observed = observed_rotor_max(conn)
        series = magnets.select_series(summary, observed)
        magnets.save_selected(series, observed)
        print(
            f"Класс магнитов по допущению: {series['series']}, предел {series['tmax_c']:.0f} °C "
            f"(наибольшая температура ротора в обучающих сессиях {observed:.1f} °C)"
        )

        with Stopwatch() as timer:
            written = offline.backfill(conn, step_s=args.step, magnet_series=str(series["series"]))
        print(
            f"История признаков: {sum(written.values())} строк по {len(written)} сессиям, "
            f"{timer.seconds:.1f} с"
        )

        redis_url = get_redis_url()
        if not redis_url:
            print("Адрес Redis не задан: оперативное хранилище не обновлено")
            return
        client = redis.Redis.from_url(redis_url, decode_responses=True)
        print(f"Оперативное хранилище: {online.materialize(conn, client)} сущностей")


if __name__ == "__main__":
    main()
