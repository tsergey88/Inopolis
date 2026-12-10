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
4. Фиксируется смещение в Kafka.
5. Некорректные сообщения отправляются в отдельную тему, прогнозы публикуются
   для API, обновляются счетчики.

Автоматическая фиксация смещения выключена. Если на шаге 2 или 3 произошел
сбой, смещение не фиксируется и пакет будет прочитан снова. Повторная
обработка безопасна: запись в базу не создает дубликатов, а отсчеты, уже
учтенные в состоянии, пропускаются. Для этого каждое сообщение должно нести
идентификатор сессии: сообщение без него считается некорректным.
"""

from __future__ import annotations

import json
import logging
import signal
from dataclasses import dataclass, field
from typing import Any, Callable

import psycopg
from pydantic import ValidationError

from src.config import SQL_DIR, get_redis_url
from src.db import connect, run_sql_file
from src.serving.engine import Engine
from src.serving.schemas import StreamSample
from src.serving.state import (
    BufferedStateStore,
    InferenceService,
    InMemoryStateStore,
    RedisStateStore,
    StateStore,
)
from streaming.config import (
    CONSUMER_GROUP,
    DEAD_LETTER_TOPIC,
    PREDICTIONS_CHANNEL,
    TELEMETRY_TOPIC,
    ensure_topics,
    kafka_bootstrap,
)

logger = logging.getLogger(__name__)

DeadLetter = Callable[[bytes | None, bytes], None]
Publish = Callable[[dict[str, Any]], None]

PREDICTION_COLUMNS: tuple[str, ...] = (
    "vehicle_id",
    "session_id",
    "t_s",
    "rotor_estimate",
    "model_used",
    "low_confidence",
    "sensor_alarm",
    "suspect_sensor",
    "reference_pm",
    "sensors",
    "kafka_partition",
    "kafka_offset",
)
INSERT_SQL = (
    f"INSERT INTO serving.predictions ({', '.join(PREDICTION_COLUMNS)}) "
    f"VALUES ({', '.join(f'%({name})s' for name in PREDICTION_COLUMNS)}) "
    "ON CONFLICT (vehicle_id, session_id, t_s) DO NOTHING"
)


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

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def write(self, results: list[dict[str, Any]]) -> None:
        """Записывает пакет результатов; при ошибке транзакция откатывается."""
        if not results:
            return
        rows = [
            {name: result[name] for name in PREDICTION_COLUMNS}
            | {"sensors": json.dumps(result["sensors"])}
            for result in results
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
    """Счетчики обработанных сообщений по зафиксированным пакетам."""

    received: int = 0
    processed: int = 0
    invalid: int = 0
    duplicates: int = 0


@dataclass
class _BatchOutcome:
    """Итог обработки одного пакета до записи и фиксации смещения."""

    results: list[dict[str, Any]] = field(default_factory=list)
    dead_letters: list[tuple[bytes | None, bytes]] = field(default_factory=list)
    duplicates: int = 0


class StreamProcessor:
    """Обработка пакетов сообщений с фиксацией смещения после записи."""

    def __init__(
        self,
        consumer: Any,
        service: InferenceService,
        store: BufferedStateStore,
        sink: Any,
        dead_letter: DeadLetter | None = None,
        publish: Publish | None = None,
    ) -> None:
        self._consumer = consumer
        self._service = service
        self._store = store
        self._sink = sink
        self._dead_letter = dead_letter
        self._publish = publish
        self.stats = BatchStats()

    def _handle(self, message: Any, outcome: _BatchOutcome) -> None:
        """Обрабатывает одно сообщение и добавляет его итог к итогу пакета."""
        try:
            sample = StreamSample.model_validate_json(message.value())
        except ValidationError:
            outcome.dead_letters.append((message.key(), message.value()))
            return
        result = self._service.handle(sample.model_dump())
        if result is None:
            outcome.duplicates += 1
            return
        result["kafka_partition"] = message.partition()
        result["kafka_offset"] = message.offset()
        outcome.results.append(result)

    def process_batch(self, messages: list[Any]) -> list[dict[str, Any]]:
        """Обрабатывает пакет. При сбое записи смещение не фиксируется.

        Некорректные сообщения уходят в отдельную тему, а счетчики меняются
        только после фиксации смещения: иначе повтор пакета после сбоя записи
        продублировал бы их.
        """
        messages = [message for message in messages if message.error() is None]
        if not messages:
            return []
        outcome = _BatchOutcome()
        try:
            for message in messages:
                self._handle(message, outcome)
            self._sink.write(outcome.results)
            self._store.flush()
        except Exception:
            # Запись не удалась: забываем изменения состояния. Смещение не
            # зафиксировано, поэтому после перезапуска пакет придет снова.
            self._store.discard()
            raise
        self._consumer.commit(asynchronous=False)

        self.stats.received += len(messages)
        self.stats.processed += len(outcome.results)
        self.stats.invalid += len(outcome.dead_letters)
        self.stats.duplicates += outcome.duplicates
        if self._dead_letter is not None:
            for key, value in outcome.dead_letters:
                self._dead_letter(key, value)
        if self._publish is not None:
            for result in outcome.results:
                self._publish(result)
        return outcome.results

    def run(
        self,
        batch_size: int = 200,
        timeout: float = 1.0,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> None:
        """Читает и обрабатывает пакеты, пока не попросят остановиться."""
        while not should_stop():
            self.process_batch(self._consumer.consume(batch_size, timeout))


def redis_publisher(client: Any) -> Publish:
    """Публикация прогноза в канал Redis автомобиля: оттуда его забирает API."""

    def publish(result: dict[str, Any]) -> None:
        client.publish(PREDICTIONS_CHANNEL + result["vehicle_id"], json.dumps(result))

    return publish


def kafka_dead_letter(producer: Any, topic: str = DEAD_LETTER_TOPIC) -> DeadLetter:
    """Отправка некорректного сообщения в тему dead letter без изменений."""

    def dead_letter(key: bytes | None, value: bytes) -> None:
        producer.produce(topic, key=key, value=value)
        producer.poll(0)

    return dead_letter


def main() -> None:
    # Клиенты Kafka и Redis импортируются здесь: модуль с обработкой пакетов
    # нужен и тестам, которые работают с подменными клиентами.
    import redis
    from confluent_kafka import Consumer, Producer

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    bootstrap = kafka_bootstrap()
    ensure_topics(bootstrap)
    conn = connect()
    run_sql_file(conn, SQL_DIR / "serving.sql")

    inner_store: StateStore = InMemoryStateStore()
    publish = None
    redis_url = get_redis_url()
    if redis_url:
        client = redis.Redis.from_url(redis_url, decode_responses=True)
        inner_store = RedisStateStore(client)
        publish = redis_publisher(client)

    dlq = Producer({"bootstrap.servers": bootstrap})
    store = BufferedStateStore(inner_store)
    consumer = Consumer(consumer_config(bootstrap))
    consumer.subscribe([TELEMETRY_TOPIC])
    processor = StreamProcessor(
        consumer,
        InferenceService(Engine.load(), store),
        store,
        PostgresSink(conn),
        kafka_dead_letter(dlq),
        publish,
    )

    stopping = False

    def stop(*_: Any) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logger.info("Обработчик запущен: группа %s, тема %s", CONSUMER_GROUP, TELEMETRY_TOPIC)
    try:
        processor.run(should_stop=lambda: stopping)
    finally:
        consumer.close()
        dlq.flush(5)
        conn.close()
        stats = processor.stats
        logger.info(
            "Остановлен. Получено %d, обработано %d, некорректных %d, повторов %d",
            stats.received,
            stats.processed,
            stats.invalid,
            stats.duplicates,
        )


if __name__ == "__main__":
    main()
