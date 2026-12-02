"""Полное обновление хранилища признаков.

Запуск:
    python -m src.feature_store.materialize

Шаги:
1. Создаются таблицы и функции, обновляется реестр признаков.
2. Справочник классов изоляции собирается с веб-страницы.
3. История признаков заполняется SQL-функциями из слоя features.
4. Последние значения переносятся в Redis.
"""

from __future__ import annotations

import argparse
import os
import time

from src.db import connect
from src.feature_store import offline, online, scrape


def main() -> None:
    parser = argparse.ArgumentParser(description="Обновление хранилища признаков")
    parser.add_argument("--no-network", action="store_true", help="не скачивать страницу, взять сохраненный справочник")
    parser.add_argument("--step", type=float, default=offline.DEFAULT_STEP_S, help="шаг сетки времени, с")
    args = parser.parse_args()

    with connect() as conn:
        offline.init_store(conn)
        classes = scrape.scrape(conn, use_network=not args.no_network)
        print(f"Справочник классов изоляции: {len(classes)} строк")

        started = time.perf_counter()
        written = offline.backfill(conn, step_s=args.step)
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
