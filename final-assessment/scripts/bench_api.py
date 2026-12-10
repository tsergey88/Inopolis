"""Замер времени ответа API на запрос оценки по одному отсчету.

Запуск при поднятых сервисах (docker compose up -d):
    python -m scripts.bench_api --url http://localhost:8000 --requests 1000

Отсчеты берутся из образца сессии data/samples/session_sample.csv по порядку,
от имени отдельного автомобиля, чтобы не мешать демонстрации. Время меряется
на стороне клиента: от отправки запроса до получения ответа, включая сеть
внутри компьютера и проверку входных данных. Первые запросы не учитываются:
в них входят установка соединения и прогрев.
"""

from __future__ import annotations

import argparse
import statistics
import time

import requests

from streaming.simulator import load_sample, to_messages

WARMUP_REQUESTS = 50


def main() -> None:
    parser = argparse.ArgumentParser(description="Замер времени ответа API")
    parser.add_argument("--url", default="http://localhost:8000")
    parser.add_argument("--requests", type=int, default=1000, help="число учитываемых запросов")
    args = parser.parse_args()

    vehicle_id = "bench-api"
    messages = list(to_messages(load_sample(), vehicle_id, session_id="bench"))
    needed = WARMUP_REQUESTS + args.requests
    if len(messages) < needed:
        raise SystemExit(f"В образце {len(messages)} отсчетов, нужно {needed}")

    session = requests.Session()
    session.delete(f"{args.url}/vehicles/{vehicle_id}", timeout=10)
    timings_ms = []
    for index, message in enumerate(messages[:needed]):
        started = time.perf_counter()
        response = session.post(f"{args.url}/predict", json=message, timeout=10)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.raise_for_status()
        if index >= WARMUP_REQUESTS:
            timings_ms.append(elapsed_ms)
    session.delete(f"{args.url}/vehicles/{vehicle_id}", timeout=10)

    timings_ms.sort()
    p95 = timings_ms[int(0.95 * (len(timings_ms) - 1))]
    print(f"Запросов: {len(timings_ms)}")
    print(
        f"Медиана: {statistics.median(timings_ms):.1f} мс, 95-й процентиль: {p95:.1f} мс, "
        f"наибольшее: {timings_ms[-1]:.1f} мс"
    )


if __name__ == "__main__":
    main()
