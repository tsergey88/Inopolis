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
import os
import time

from src.db import connect, read_frame
from src.feature_store import magnets, offline, online


def main() -> None:
    parser = argparse.ArgumentParser(description="Обновление хранилища признаков")
    parser.add_argument("--no-network", action="store_true", help="не скачивать каталоги, взять сохраненный файл")
    parser.add_argument("--step", type=float, default=offline.DEFAULT_STEP_S, help="шаг сетки времени, с")
    args = parser.parse_args()

    with connect() as conn:
        offline.init_store(conn)
        grades = magnets.collect(use_network=not args.no_network)
        summary, conflicts = magnets.consensus(grades)
        magnets.save_to_db(conn, grades, summary)
        print(f"Каталоги магнитов: {len(grades)} марок, классов {len(summary)}")
        if not conflicts.empty:
            print("Источники расходятся сильнее допуска по классам: " + ", ".join(conflicts["series"]))

        observed = read_frame(conn, "SELECT max(pm_max) AS pm FROM enriched.sessions")["pm"].iloc[0]
        series = magnets.select_series(summary, float(observed))
        magnets.save_selected(series, float(observed))
        print(
            f"Класс магнитов по допущению: {series['series']}, предел {series['tmax_c']:.0f} °C "
            f"(наибольшая температура ротора в данных {observed:.1f} °C)"
        )

        started = time.perf_counter()
        written = offline.backfill(conn, step_s=args.step, magnet_series=str(series["series"]))
        print(
            f"История признаков: {sum(written.values())} строк по {len(written)} сессиям, "
            f"{time.perf_counter() - started:.1f} с"
        )

        redis_url = os.getenv("REDIS_URL", "")
        if not redis_url:
            print("Адрес Redis не задан: оперативное хранилище не обновлено")
            return
        import redis

        client = redis.Redis.from_url(redis_url, decode_responses=True)
        print(f"Оперативное хранилище: {online.materialize(conn, client)} сущностей")


if __name__ == "__main__":
    main()
