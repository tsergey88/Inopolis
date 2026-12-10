"""Producer: отправляет поток сигналов автомобиля в Kafka.

Примеры запуска:
    # сессия 70 из базы, в 20 раз быстрее реального времени
    python -m streaming.producer --profile 70 --speed 20

    # синтетические данные: двигатель, которого модель никогда не видела
    python -m streaming.producer --synthetic --speed 20

    # пример из файла без базы, со смещением датчика обмотки на 15 градусов
    python -m streaming.producer --sample --speed 50 \
        --fault-sensor stator_winding --fault-kind offset --fault-start 600 --fault-magnitude 15

Как устроена отправка:
- маршрутизация: исправные сообщения идут в тему telemetry, сообщения, не
  прошедшие проверку формата, в тему telemetry.dlq. Ключ сообщения это
  идентификатор автомобиля, поэтому все отсчеты одного автомобиля попадают
  в один раздел и читаются по порядку;
- отправка асинхронная: produce кладет сообщение в буфер клиента и сразу
  возвращает управление, результат доставки приходит в обратный вызов;
- повторы: при сбое клиент сам повторяет отправку, идемпотентность
  исключает дубликаты и нарушение порядка при повторах.
"""

from __future__ import annotations

import argparse
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from pydantic import ValidationError

from src.db import connect
from src.serving.schemas import StreamSample
from streaming.config import (
    DEAD_LETTER_TOPIC,
    TELEMETRY_TOPIC,
    ensure_topics,
    kafka_bootstrap,
)
from streaming.simulator import (
    SAMPLE_SESSION,
    Fault,
    describe,
    load_sample,
    load_session,
    load_synthetic,
    session_role,
    to_messages,
)


def producer_config(bootstrap: str) -> dict[str, Any]:
    """Настройки клиента: подтверждение всеми репликами, повторы без дубликатов."""
    return {
        "bootstrap.servers": bootstrap,
        "acks": "all",
        "enable.idempotence": True,
        "retries": 10,
        "retry.backoff.ms": 200,
        "delivery.timeout.ms": 30000,
        # Небольшая задержка позволяет клиенту собирать сообщения в пакеты.
        "linger.ms": 20,
    }


def route(
    message: dict[str, Any],
    telemetry_topic: str = TELEMETRY_TOPIC,
    dead_letter_topic: str = DEAD_LETTER_TOPIC,
) -> str:
    """Выбирает тему для сообщения: исправные в основную, остальные в отдельную.

    Проверка та же, что в обработчике потока, поэтому сообщение, которое он
    не примет (например, без идентификатора сессии), сразу уходит в отдельную тему.
    """
    try:
        StreamSample.model_validate(message)
    except ValidationError:
        return dead_letter_topic
    return telemetry_topic


@dataclass
class DeliveryStats:
    """Счетчики отправки: поставлено в очередь, доставлено, не доставлено, в отдельную тему."""

    sent: int = 0
    delivered: int = 0
    failed: int = 0
    dead_letter: int = 0


class TelemetryProducer:
    """Асинхронная отправка сообщений с учетом результата доставки."""

    def __init__(
        self,
        client: Any,
        telemetry_topic: str = TELEMETRY_TOPIC,
        dead_letter_topic: str = DEAD_LETTER_TOPIC,
    ) -> None:
        self._client = client
        self._telemetry_topic = telemetry_topic
        self._dead_letter_topic = dead_letter_topic
        self.stats = DeliveryStats()

    @classmethod
    def connect(cls, bootstrap: str | None = None, **topics: str) -> "TelemetryProducer":
        """Создает producer с клиентом Kafka; topics переопределяют имена тем."""
        from confluent_kafka import Producer

        return cls(Producer(producer_config(bootstrap or kafka_bootstrap())), **topics)

    def _on_delivery(self, error: Any, message: Any) -> None:
        """Вызывается клиентом, когда брокер подтвердил сообщение или повторы исчерпаны."""
        if error is None:
            self.stats.delivered += 1
        else:
            self.stats.failed += 1

    def send(self, message: dict[str, Any]) -> str:
        """Ставит сообщение в очередь отправки и возвращает выбранную тему."""
        topic = route(message, self._telemetry_topic, self._dead_letter_topic)
        key = str(message.get("vehicle_id", "")).encode("utf-8")
        value = json.dumps(message, ensure_ascii=False).encode("utf-8")
        while True:
            try:
                self._client.produce(topic, key=key, value=value, on_delivery=self._on_delivery)
                break
            except BufferError:
                # Буфер клиента полон: ждем, пока часть сообщений уйдет.
                self._client.poll(0.5)
        self.stats.sent += 1
        if topic == self._dead_letter_topic:
            self.stats.dead_letter += 1
        # Обрабатываем накопившиеся подтверждения, не блокируя отправку.
        self._client.poll(0)
        return topic

    def flush(self, timeout: float = 30.0) -> int:
        """Ждет доставки всех сообщений. Возвращает число оставшихся в очереди."""
        return self._client.flush(timeout)


def replay(
    producer: TelemetryProducer,
    messages: Iterable[dict[str, Any]],
    speed: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> DeliveryStats:
    """Отправляет сообщения с исходными интервалами времени, ускоренными в speed раз.

    При speed = 0 сообщения отправляются без пауз.
    """
    previous_t = None
    for message in messages:
        t_s = message.get("t_s")
        if speed > 0 and previous_t is not None and isinstance(t_s, (int, float)):
            pause = (t_s - previous_t) / speed
            if pause > 0:
                sleep(pause)
        if isinstance(t_s, (int, float)):
            previous_t = t_s
        producer.send(message)
    producer.flush()
    return producer.stats


def main() -> None:
    parser = argparse.ArgumentParser(description="Имитатор автомобиля: поток сигналов в Kafka")
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument("--profile", type=int, help="номер сессии из PostgreSQL")
    source_group.add_argument("--sample", action="store_true", help="пример сессии из data/samples")
    source_group.add_argument(
        "--synthetic",
        action="store_true",
        help="синтетические данные упрощенной модели: другой двигатель, не из датасета",
    )
    parser.add_argument("--vehicle", default=None, help="идентификатор автомобиля")
    parser.add_argument("--speed", type=float, default=1.0, help="ускорение времени; 0: без пауз")
    parser.add_argument(
        "--limit", type=int, default=None, help="наибольшее число отправляемых отсчетов"
    )
    parser.add_argument("--fault-sensor", default=None, help="датчик с неисправностью")
    parser.add_argument("--fault-kind", default="offset", help="offset, stuck или drift")
    parser.add_argument("--fault-start", type=float, default=600.0, help="начало неисправности, с")
    parser.add_argument(
        "--fault-magnitude", type=float, default=15.0, help="величина неисправности"
    )
    parser.add_argument(
        "--description",
        default=None,
        help="описание для интерфейса, по умолчанию составляется само",
    )
    args = parser.parse_args()

    if args.sample:
        frame, default_vehicle = load_sample(), "sim-sample"
        source, role = f"стендовая запись, сессия {SAMPLE_SESSION}", "test"
    elif args.synthetic:
        frame, default_vehicle = load_synthetic(), "sim-synthetic"
        source, role = "синтетические данные упрощенной тепловой модели", "synthetic"
    else:
        with connect() as conn:
            frame = load_session(conn, args.profile)
        default_vehicle = f"sim-{args.profile}"
        source, role = f"стендовая запись, сессия {args.profile}", session_role(args.profile)
    if args.limit:
        frame = frame.iloc[: args.limit]

    fault = None
    if args.fault_sensor:
        fault = Fault(args.fault_sensor, args.fault_kind, args.fault_start, args.fault_magnitude)

    vehicle_id = args.vehicle or default_vehicle
    session_id = uuid.uuid4().hex[:12]
    bootstrap = kafka_bootstrap()
    ensure_topics(bootstrap)
    producer = TelemetryProducer.connect(bootstrap)
    print(
        f"Автомобиль {vehicle_id}, сессия {session_id}, отсчетов {len(frame)}, "
        f"скорость x{args.speed:g}"
    )
    description = args.description or describe(source, len(frame), args.speed, fault, role)
    print(description)
    stats = replay(
        producer, to_messages(frame, vehicle_id, fault, session_id, description), args.speed
    )
    print(f"Отправлено {stats.sent}, доставлено {stats.delivered}, не доставлено {stats.failed}")


if __name__ == "__main__":
    main()
