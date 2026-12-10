"""Сквозной тест потока на настоящих Kafka, PostgreSQL и Redis.

Тест работает в собственных темах Kafka, в отдельной базе PostgreSQL и в отдельной
базе Redis, поэтому не мешает запущенным сервисам проекта и не оставляет в них
следов. Тест пропускается, если какой-то из сервисов недоступен.
"""

import json
import time
import uuid

import pytest

from src.config import SQL_DIR, get_redis_url
from src.db import connect, read_frame, run_sql_file
from src.serving.engine import Engine
from src.serving.state import BufferedStateStore, InferenceService, RedisStateStore
from streaming.config import ensure_topics, kafka_bootstrap
from streaming.consumer import PostgresSink, StreamProcessor, consumer_config
from streaming.producer import TelemetryProducer, replay
from streaming.simulator import load_sample, to_messages

pytestmark = pytest.mark.integration

N_MESSAGES = 300


@pytest.fixture(scope="module")
def kafka():
    confluent_kafka = pytest.importorskip("confluent_kafka")
    bootstrap = kafka_bootstrap()
    suffix = uuid.uuid4().hex[:8]
    topics = {
        "telemetry_topic": f"test.telemetry.{suffix}",
        "dead_letter_topic": f"test.telemetry.dlq.{suffix}",
    }
    try:
        ensure_topics(bootstrap, **topics)
    except Exception:
        pytest.skip("Kafka недоступна, тест потока пропущен")
    yield confluent_kafka, bootstrap, topics
    # Темы теста удаляются, чтобы не накапливаться в брокере.
    from confluent_kafka.admin import AdminClient

    admin = AdminClient({"bootstrap.servers": bootstrap})
    for future in admin.delete_topics(list(topics.values())).values():
        future.result(timeout=30)


@pytest.fixture(scope="module")
def redis_client():
    redis = pytest.importorskip("redis")
    if not get_redis_url():
        pytest.skip("Адрес Redis не задан, тест потока пропущен")
    # Отдельная база Redis для теста: рабочие сервисы хранят состояние в базе 0.
    test_url = get_redis_url().rsplit("/", 1)[0] + "/15"
    client = redis.Redis.from_url(test_url, decode_responses=True)
    try:
        client.ping()
    except redis.exceptions.ConnectionError:
        pytest.skip("Redis недоступен, тест потока пропущен")
    return client


def test_stream_end_to_end(test_database, kafka, redis_client):
    confluent_kafka, bootstrap, topics = kafka
    vehicle_id = f"it-{uuid.uuid4().hex[:8]}"
    session_id = uuid.uuid4().hex[:8]
    group = f"it-group-{uuid.uuid4().hex[:8]}"
    messages = list(to_messages(load_sample(), vehicle_id, session_id=session_id))[:N_MESSAGES]

    # Отправка: все исправные сообщения и одно испорченное.
    producer = TelemetryProducer.connect(bootstrap, **topics)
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
        consumer.subscribe([topics["telemetry_topic"]])
        processor = StreamProcessor(
            consumer,
            InferenceService(engine, store),
            store,
            PostgresSink(conn),
            publish=lambda result: (
                published.append(result) if result["vehicle_id"] == vehicle_id else None
            ),
        )
        try:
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
    # Первые минуты сессии: история еще не накоплена, поэтому допуск шире среднего.
    assert (rows["rotor_estimate"] - rows["reference_pm"]).abs().mean() < 8.0
    assert quality["samples"].iloc[0] == N_MESSAGES
    assert quality["mae"].iloc[0] < 8.0

    # Состояние автомобиля сохранено в Redis.
    state = json.loads(redis_client.get(f"vehicle_state:{vehicle_id}"))
    assert state["last_t"] == messages[-1]["t_s"]
    assert state["session_id"] == session_id

    # Смещение зафиксировано: тот же потребитель после перезапуска ничего не получает заново.
    again = confluent_kafka.Consumer(consumer_config(bootstrap, group))
    again.subscribe([topics["telemetry_topic"]])
    try:
        repeated = [m for m in again.consume(500, 5.0) if m.error() is None]
    finally:
        again.close()
    assert repeated == []

    # Испорченное сообщение лежит в отдельной теме.
    dlq = confluent_kafka.Consumer(consumer_config(bootstrap, f"{group}-dlq"))
    dlq.subscribe([topics["dead_letter_topic"]])
    try:
        deadline = time.monotonic() + 30
        found = False
        while not found and time.monotonic() < deadline:
            for message in dlq.consume(100, 1.0):
                if (
                    message.error() is None
                    and json.loads(message.value())["vehicle_id"] == vehicle_id
                ):
                    found = True
    finally:
        dlq.close()
    assert found

    redis_client.delete(f"vehicle_state:{vehicle_id}")


def test_producer_sends_session_from_database(test_database, kafka, tmp_path):
    """Producer берет сессию из слоя enriched в PostgreSQL и доставляет ее в Kafka целиком."""
    from src.data.synthetic import generate_dataset
    from src.etl_pipeline import run_pipeline
    from streaming.simulator import load_session

    confluent_kafka, bootstrap, topics = kafka
    path = tmp_path / "measures.csv"
    generate_dataset(n_sessions=2, n_rows=400, seed=31).to_csv(path, index=False)
    with connect() as conn:
        run_pipeline(conn, path)
        frame = load_session(conn, 2)
        with pytest.raises(ValueError, match="не найдена"):
            load_session(conn, 999)

    vehicle_id = f"db-{uuid.uuid4().hex[:8]}"
    messages = list(to_messages(frame, vehicle_id, session_id="db"))
    stats = replay(TelemetryProducer.connect(bootstrap, **topics), messages, speed=0)

    assert len(frame) == 400
    assert stats.sent == stats.delivered == 400
    assert stats.dead_letter == 0

    consumer = confluent_kafka.Consumer(
        consumer_config(bootstrap, f"db-check-{uuid.uuid4().hex[:8]}")
    )
    consumer.subscribe([topics["telemetry_topic"]])
    received = []
    deadline = time.monotonic() + 60
    try:
        while len(received) < 400 and time.monotonic() < deadline:
            for message in consumer.consume(500, 1.0):
                if message.error() is None and message.key() == vehicle_id.encode():
                    received.append(json.loads(message.value()))
    finally:
        consumer.close()

    assert [item["t_s"] for item in received] == list(frame["t_s"])
    assert received[0]["stator_winding"] == pytest.approx(frame["stator_winding"].iloc[0], abs=1e-3)
