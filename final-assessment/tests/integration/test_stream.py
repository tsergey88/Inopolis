"""Сквозной тест потока на настоящих Kafka, PostgreSQL и Redis.

Тест пропускается, если какой-то из сервисов недоступен.
"""

import json
import time
import uuid

import pytest

from src.config import SQL_DIR
from src.db import connect, read_frame, run_sql_file
from src.serving.engine import Engine
from src.serving.state import BufferedStateStore, InferenceService, RedisStateStore
from streaming.config import DEAD_LETTER_TOPIC, TELEMETRY_TOPIC, ensure_topics, kafka_bootstrap, redis_url
from streaming.consumer import PostgresSink, StreamProcessor, consumer_config
from streaming.producer import TelemetryProducer, replay
from streaming.simulator import load_sample, to_messages

pytestmark = pytest.mark.integration

N_MESSAGES = 300


@pytest.fixture(scope="module")
def kafka():
    confluent_kafka = pytest.importorskip("confluent_kafka")
    bootstrap = kafka_bootstrap()
    try:
        ensure_topics(bootstrap)
    except Exception:
        pytest.skip("Kafka недоступна, тест потока пропущен")
    return confluent_kafka, bootstrap


@pytest.fixture(scope="module")
def redis_client():
    redis = pytest.importorskip("redis")
    if not redis_url():
        pytest.skip("Адрес Redis не задан, тест потока пропущен")
    # Отдельная база Redis для теста. Рабочий обработчик потока читает ту же тему
    # и хранит состояние автомобилей в базе 0: в общей базе он успел бы обработать
    # сообщения теста первым, и тест увидел бы их как повторную доставку.
    test_url = redis_url().rsplit("/", 1)[0] + "/15"
    client = redis.Redis.from_url(test_url, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis недоступен, тест потока пропущен")
    return client


def test_stream_end_to_end(test_database, kafka, redis_client):
    confluent_kafka, bootstrap = kafka
    vehicle_id = f"it-{uuid.uuid4().hex[:8]}"
    session_id = uuid.uuid4().hex[:8]
    group = f"it-group-{uuid.uuid4().hex[:8]}"
    messages = list(to_messages(load_sample(), vehicle_id, session_id=session_id))[:N_MESSAGES]

    # Отправка: все исправные сообщения и одно испорченное.
    producer = TelemetryProducer.connect(bootstrap)
    stats = replay(producer, messages + [{**messages[0], "coolant": 9999.0}], speed=0)
    assert stats.delivered == N_MESSAGES + 1
    assert stats.failed == 0
    assert stats.dead_letter == 1

    # Обработка: новая группа читает тему с начала.
    engine = Engine.load()
    store = BufferedStateStore(RedisStateStore(redis_client))
    published = []
    with connect() as conn:
        run_sql_file(conn, SQL_DIR / "serving.sql")
        consumer = confluent_kafka.Consumer(consumer_config(bootstrap, group))
        consumer.subscribe([TELEMETRY_TOPIC])
        processor = StreamProcessor(
            consumer, InferenceService(engine, store), store, PostgresSink(conn),
            publish=lambda result: published.append(result) if result["vehicle_id"] == vehicle_id else None,
        )
        try:
            # В теме могут быть сообщения прежних запусков, поэтому ждем именно свои.
            deadline = time.monotonic() + 90
            while len(published) < N_MESSAGES and time.monotonic() < deadline:
                processor.process_batch(consumer.consume(200, 1.0))
        finally:
            consumer.close()

        rows = read_frame(
            conn,
            "SELECT t_s, rotor_estimate, reference_pm, model_used, kafka_offset "
            "FROM serving.predictions WHERE vehicle_id = %s AND session_id = %s ORDER BY t_s",
            (vehicle_id, session_id),
        )
        quality = read_frame(
            conn, "SELECT * FROM serving.quality_by_session WHERE vehicle_id = %s", (vehicle_id,)
        )

    # Все отсчеты записаны по одному разу и по порядку.
    assert len(rows) == N_MESSAGES
    assert list(rows["t_s"]) == [m["t_s"] for m in messages]
    assert rows["kafka_offset"].is_monotonic_increasing
    assert (rows["rotor_estimate"] - rows["reference_pm"]).abs().mean() < 5.0
    assert quality["samples"].iloc[0] == N_MESSAGES
    assert quality["mae"].iloc[0] < 5.0

    # Состояние автомобиля сохранено в Redis.
    state = json.loads(redis_client.get(f"vehicle_state:{vehicle_id}"))
    assert state["last_t"] == messages[-1]["t_s"]
    assert state["session_id"] == session_id

    # Смещение зафиксировано: тот же потребитель после перезапуска не получает
    # сообщения теста заново. Чужие сообщения в теме возможны: ее может
    # в это же время наполнять имитатор.
    again = confluent_kafka.Consumer(consumer_config(bootstrap, group))
    again.subscribe([TELEMETRY_TOPIC])
    try:
        repeated = [
            m for m in again.consume(500, 5.0)
            if m.error() is None and m.key() == vehicle_id.encode()
        ]
    finally:
        again.close()
    assert repeated == []

    # Испорченное сообщение лежит в отдельной теме.
    dlq = confluent_kafka.Consumer(consumer_config(bootstrap, f"{group}-dlq"))
    dlq.subscribe([DEAD_LETTER_TOPIC])
    try:
        deadline = time.monotonic() + 30
        found = False
        while not found and time.monotonic() < deadline:
            for message in dlq.consume(100, 1.0):
                if message.error() is None and json.loads(message.value())["vehicle_id"] == vehicle_id:
                    found = True
    finally:
        dlq.close()
    assert found

    redis_client.delete(f"vehicle_state:{vehicle_id}")
