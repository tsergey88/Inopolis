"""Consumer: читает сигналы из Kafka, считает оценки и записывает их в хранилище.

Запуск:
    python -m streaming.consumer

Несколько экземпляров можно запускать одновременно: они входят в одну группу
потребителей, и Kafka делит между ними разделы темы. Отсчеты одного автомобиля
всегда попадают в один раздел, значит, их обрабатывает один экземпляр
и порядок не нарушается.

Порядок обработки пакета сообщений:
1. Сообщения проверяются и обрабатываются моделью. Состояние автомобилей
   в это время меняется только в памяти.
2. Результаты одной транзакцией записываются в PostgreSQL.
3. Состояние автомобилей сохраняется в хранилище.
4. И только после этого фиксируется смещение в Kafka.

Автоматическая фиксация смещения выключена. Если на шаге 2 или 3 произошел
сбой, смещение не фиксируется и пакет будет прочитан снова. Повторная
обработка безопасна: запись в базу не создает дубликатов, а отсчеты, уже
учтенные в состоянии, пропускаются. Для этого каждое сообщение должно нести
идентификатор сессии: сообщение без него считается некорректным.
"""

from __future__ import annotations

import json
import signal
from dataclasses import dataclass
from typing import Any, Callable

from pydantic import ValidationError

from src.config import SQL_DIR
from src.serving.schemas import StreamSample
from src.serving.state import BufferedStateStore, InferenceService
from streaming.config import (
    CONSUMER_GROUP,
    DEAD_LETTER_TOPIC,
    TELEMETRY_TOPIC,
    ensure_topics,
    kafka_bootstrap,
    redis_url,
)

PREDICTIONS_CHANNEL = "predictions:"

INSERT_SQL = """
    INSERT INTO serving.predictions (
        vehicle_id, session_id, t_s, rotor_estimate, model_used, low_confidence,
        sensor_alarm, suspect_sensor, reference_pm, sensors, kafka_partition, kafka_offset
    )
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (vehicle_id, session_id, t_s) DO NOTHING
"""


def consumer_config(bootstrap: str, group: str = CONSUMER_GROUP) -> dict[str, Any]:
    """Настройки клиента: группа потребителей и ручная фиксация смещения."""
    return {
        "bootstrap.servers": bootstrap,
        "group.id": group,
        "enable.auto.commit": False,
        # Новая группа начинает с самого начала темы, чтобы ничего не пропустить.
        "auto.offset.reset": "earliest",
    }


class PostgresSink:
    """Запись результатов в журнал прогнозов одной транзакцией на пакет."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def write(self, results: list[dict[str, Any]]) -> None:
        if not results:
            return
        rows = [
            (
                r["vehicle_id"], r.get("session_id") or "", r["t_s"], r["rotor_estimate"],
                r["model_used"], r["low_confidence"], r["sensor_alarm"], r["suspect_sensor"],
                r["reference_pm"], json.dumps(r["sensors"]), r.get("kafka_partition"),
                r.get("kafka_offset"),
            )
            for r in results
        ]
        try:
            with self._conn.cursor() as cur:
                cur.executemany(INSERT_SQL, rows)
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise


@dataclass
class BatchStats:
    received: int = 0
    processed: int = 0
    invalid: int = 0
    duplicates: int = 0


class StreamProcessor:
    """Обработка пакетов сообщений с фиксацией смещения после записи."""

    def __init__(
        self,
        consumer: Any,
        service: InferenceService,
        store: BufferedStateStore,
        sink: Any,
        dead_letter: Callable[[bytes | None, bytes], None] | None = None,
        publish: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._consumer = consumer
        self._service = service
        self._store = store
        self._sink = sink
        self._dead_letter = dead_letter
        self._publish = publish
        self.stats = BatchStats()

    def _handle(self, message: Any) -> dict[str, Any] | None:
        """Обрабатывает одно сообщение. Некорректное уходит в отдельную тему."""
        try:
            sample = StreamSample.model_validate_json(message.value())
        except ValidationError:
            self.stats.invalid += 1
            if self._dead_letter is not None:
                self._dead_letter(message.key(), message.value())
            return None
        result = self._service.handle(sample.model_dump())
        if result is None:
            self.stats.duplicates += 1
            return None
        result["kafka_partition"] = message.partition()
        result["kafka_offset"] = message.offset()
        return result

    def process_batch(self, messages: list[Any]) -> list[dict[str, Any]]:
        """Обрабатывает пакет. При сбое записи смещение не фиксируется."""
        messages = [message for message in messages if message.error() is None]
        if not messages:
            return []
        self.stats.received += len(messages)
        results = []
        try:
            for message in messages:
                result = self._handle(message)
                if result is not None:
                    results.append(result)
            self._sink.write(results)
            self._store.flush()
        except Exception:
            # Запись не удалась: забываем изменения состояния. Смещение не
            # зафиксировано, поэтому после перезапуска пакет придет снова.
            self._store.discard()
            self.stats.received -= len(messages)
            raise
        # Смещение фиксируется синхронно и только после успешной записи.
        self._consumer.commit(asynchronous=False)
        self.stats.processed += len(results)
        if self._publish is not None:
            for result in results:
                self._publish(result)
        return results

    def run(
        self,
        batch_size: int = 200,
        timeout: float = 1.0,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        """Читает и обрабатывает пакеты, пока не попросят остановиться."""
        while not should_stop():
            self.process_batch(self._consumer.consume(batch_size, timeout))


def main() -> None:
    from confluent_kafka import Consumer, Producer

    from src.db import connect, run_sql_file
    from src.serving.engine import Engine
    from src.serving.state import InMemoryStateStore, RedisStateStore

    bootstrap = kafka_bootstrap()
    ensure_topics(bootstrap)
    conn = connect()
    run_sql_file(conn, SQL_DIR / "serving.sql")

    publish = None
    inner_store: Any = InMemoryStateStore()
    if redis_url():
        import redis

        client = redis.Redis.from_url(redis_url(), decode_responses=True)
        inner_store = RedisStateStore(client)

        def publish(result: dict[str, Any]) -> None:
            client.publish(PREDICTIONS_CHANNEL + result["vehicle_id"], json.dumps(result))

    dlq = Producer({"bootstrap.servers": bootstrap})

    def dead_letter(key: bytes | None, value: bytes) -> None:
        dlq.produce(DEAD_LETTER_TOPIC, key=key, value=value)
        dlq.poll(0)

    store = BufferedStateStore(inner_store)
    consumer = Consumer(consumer_config(bootstrap))
    consumer.subscribe([TELEMETRY_TOPIC])
    processor = StreamProcessor(
        consumer, InferenceService(Engine.load(), store), store, PostgresSink(conn),
        dead_letter, publish,
    )

    stopping = False

    def stop(*_: Any) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print(f"Обработчик запущен: группа {CONSUMER_GROUP}, тема {TELEMETRY_TOPIC}")
    try:
        processor.run(should_stop=lambda: stopping)
    finally:
        consumer.close()
        dlq.flush(5)
        conn.close()
        stats = processor.stats
        print(
            f"Остановлен. Получено {stats.received}, обработано {stats.processed}, "
            f"некорректных {stats.invalid}, повторов {stats.duplicates}"
        )


if __name__ == "__main__":
    main()
