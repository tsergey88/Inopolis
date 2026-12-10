"""Тесты producer и consumer на подменных клиентах Kafka."""

import json

import pytest

from src.serving.state import BufferedStateStore, InferenceService, InMemoryStateStore
from streaming.config import CONSUMER_GROUP, DEAD_LETTER_TOPIC, TELEMETRY_TOPIC
from streaming.consumer import (
    PostgresSink,
    StreamProcessor,
    consumer_config,
    kafka_dead_letter,
    redis_publisher,
)
from streaming.producer import TelemetryProducer, producer_config, replay, route


@pytest.fixture(scope="module")
def messages(messages):
    """Первые 60 отсчетов общего потока с идентификатором сессии, как их шлет имитатор."""
    return [{**message, "session_id": "s1"} for message in messages[:60]]


# Producer


class FakeKafkaProducer:
    """Запоминает отправленное и подтверждает доставку при poll и flush."""

    def __init__(self, buffer_errors: int = 0, fail_delivery: bool = False) -> None:
        self.produced: list[dict] = []
        self._callbacks: list = []
        self._buffer_errors = buffer_errors
        self._fail_delivery = fail_delivery
        self.polls = 0

    def produce(self, topic, key=None, value=None, on_delivery=None):
        if self._buffer_errors > 0:
            self._buffer_errors -= 1
            raise BufferError("очередь заполнена")
        self.produced.append({"topic": topic, "key": key, "value": value})
        self._callbacks.append(on_delivery)

    def _deliver(self):
        for callback in self._callbacks:
            callback("ошибка доставки" if self._fail_delivery else None, None)
        self._callbacks.clear()

    def poll(self, timeout):
        self.polls += 1
        self._deliver()

    def flush(self, timeout=None):
        self._deliver()
        return 0


def test_producer_config_is_reliable():
    config = producer_config("broker:9092")

    assert config["bootstrap.servers"] == "broker:9092"
    assert config["acks"] == "all"
    assert config["enable.idempotence"] is True
    assert config["retries"] > 0


def test_route_valid_and_invalid(messages):
    assert route(messages[0]) == TELEMETRY_TOPIC
    assert route({**messages[0], "coolant": 5000.0}) == DEAD_LETTER_TOPIC
    assert route({"vehicle_id": "car-1"}) == DEAD_LETTER_TOPIC
    # Без идентификатора сессии сообщение не примет обработчик потока.
    without_session = {key: value for key, value in messages[0].items() if key != "session_id"}
    assert route(without_session) == DEAD_LETTER_TOPIC


def test_send_uses_vehicle_id_as_key(messages):
    client = FakeKafkaProducer()
    producer = TelemetryProducer(client)

    topic = producer.send(messages[0])
    producer.flush()

    sent = client.produced[0]
    assert topic == sent["topic"] == TELEMETRY_TOPIC
    assert sent["key"] == b"car-1"
    assert json.loads(sent["value"]) == messages[0]
    assert producer.stats.sent == producer.stats.delivered == 1
    assert producer.stats.failed == 0


def test_send_routes_broken_message_to_dead_letter(messages):
    client = FakeKafkaProducer()
    producer = TelemetryProducer(client)

    producer.send({**messages[0], "i_s": -1.0})

    assert client.produced[0]["topic"] == DEAD_LETTER_TOPIC
    assert producer.stats.dead_letter == 1


def test_producer_uses_given_topics(messages):
    client = FakeKafkaProducer()
    producer = TelemetryProducer(client, telemetry_topic="t.main", dead_letter_topic="t.bad")

    producer.send(messages[0])
    producer.send({**messages[0], "i_s": -1.0})

    assert [item["topic"] for item in client.produced] == ["t.main", "t.bad"]
    assert producer.stats.dead_letter == 1


def test_send_waits_when_buffer_is_full(messages):
    client = FakeKafkaProducer(buffer_errors=2)
    producer = TelemetryProducer(client)

    producer.send(messages[0])

    assert len(client.produced) == 1
    assert client.polls >= 2


def test_failed_delivery_is_counted(messages):
    producer = TelemetryProducer(FakeKafkaProducer(fail_delivery=True))

    producer.send(messages[0])
    producer.flush()

    assert producer.stats.failed == 1
    assert producer.stats.delivered == 0


def test_replay_keeps_time_intervals(messages):
    pauses = []
    producer = TelemetryProducer(FakeKafkaProducer())

    stats = replay(producer, messages[:5], speed=10.0, sleep=pauses.append)

    # Отсчеты идут через 5 секунд, при ускорении в 10 раз пауза 0,5 секунды.
    assert pauses == pytest.approx([0.5] * 4)
    assert stats.sent == stats.delivered == 5


def test_replay_without_pauses(messages):
    pauses = []

    replay(TelemetryProducer(FakeKafkaProducer()), messages[:5], speed=0, sleep=pauses.append)

    assert pauses == []


# Consumer


class FakeMessage:
    def __init__(self, payload, offset, error=None, partition=0):
        self._value = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self._offset, self._error, self._partition = offset, error, partition

    def value(self):
        return self._value

    def key(self):
        return b"car-1"

    def error(self):
        return self._error

    def partition(self):
        return self._partition

    def offset(self):
        return self._offset


class FakeConsumer:
    def __init__(self, events, batches=()):
        self.events = events
        self.commits = 0
        self._batches = list(batches)

    def commit(self, asynchronous=True):
        assert asynchronous is False
        self.commits += 1
        self.events.append("commit")

    def consume(self, batch_size, timeout):
        return self._batches.pop(0) if self._batches else []


class FakeSink:
    def __init__(self, events, failures: int = 0):
        self.events = events
        self.rows: list[dict] = []
        self.failures = failures

    def write(self, results):
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("база недоступна")
        self.rows.extend(results)
        self.events.append("write")


def make_processor(engine, failures=0, **kwargs):
    events: list[str] = []
    inner = InMemoryStateStore()
    store = BufferedStateStore(inner)
    consumer = FakeConsumer(events)
    sink = FakeSink(events, failures)
    processor = StreamProcessor(consumer, InferenceService(engine, store), store, sink, **kwargs)
    return processor, consumer, sink, inner, events


def as_batch(messages, start=0):
    return [FakeMessage(message, start + i) for i, message in enumerate(messages)]


def test_consumer_config_disables_auto_commit():
    config = consumer_config("broker:9092")

    assert config["enable.auto.commit"] is False
    assert config["group.id"] == CONSUMER_GROUP


def test_offset_is_committed_only_after_write(engine, messages):
    processor, consumer, sink, inner, events = make_processor(engine)

    results = processor.process_batch(as_batch(messages[:20]))

    assert events == ["write", "commit"]
    assert len(results) == len(sink.rows) == 20
    assert results[5]["kafka_offset"] == 5
    assert inner.get("car-1") is not None
    assert processor.stats.processed == 20


def test_failed_write_does_not_commit_or_save_state(engine, messages):
    processor, consumer, sink, inner, events = make_processor(engine, failures=1)

    with pytest.raises(ConnectionError):
        processor.process_batch(as_batch(messages[:20]))

    assert consumer.commits == 0
    assert sink.rows == []
    assert inner.get("car-1") is None
    assert processor.stats.received == 0


def test_batch_is_processed_again_after_failure_with_same_result(engine, messages):
    """После сбоя тот же пакет приходит снова и дает те же оценки, что без сбоя."""
    failing, consumer, sink, _, events = make_processor(engine, failures=1)
    with pytest.raises(ConnectionError):
        failing.process_batch(as_batch(messages[:20]))
    retried = failing.process_batch(as_batch(messages[:20]))

    clean, *_ = make_processor(engine)
    expected = clean.process_batch(as_batch(messages[:20]))

    assert events == ["write", "commit"]
    assert [r["rotor_estimate"] for r in retried] == pytest.approx(
        [r["rotor_estimate"] for r in expected]
    )


def test_redelivered_batch_is_skipped(engine, messages):
    """Сбой после записи, но до фиксации смещения: пакет приходит повторно и не учитывается дважды."""
    processor, consumer, sink, _, _ = make_processor(engine)
    processor.process_batch(as_batch(messages[:20]))

    again = processor.process_batch(as_batch(messages[:20]))
    following = processor.process_batch(as_batch(messages[20:21], start=20))

    clean, *_ = make_processor(engine)
    expected = clean.process_batch(as_batch(messages[:21]))[-1]

    assert again == []
    assert processor.stats.duplicates == 20
    assert len(sink.rows) == 21
    assert consumer.commits == 3
    assert following[0]["rotor_estimate"] == pytest.approx(expected["rotor_estimate"])


def test_invalid_message_goes_to_dead_letter(engine, messages):
    dead = []
    processor, consumer, sink, _, _ = make_processor(
        engine, dead_letter=lambda key, value: dead.append((key, value))
    )
    batch = [
        FakeMessage(messages[0], 0),
        FakeMessage(b"not json", 1),
        FakeMessage({**messages[1], "coolant": 999.0}, 2),
        FakeMessage(messages[1], 3),
    ]

    results = processor.process_batch(batch)

    assert len(results) == 2
    assert len(dead) == 2
    assert dead[0] == (b"car-1", b"not json")
    assert processor.stats.invalid == 2
    # Пакет с испорченными сообщениями все равно фиксируется, иначе он блокировал бы поток.
    assert consumer.commits == 1


def test_dead_letters_and_counters_are_not_repeated_after_failed_write(engine, messages):
    """Сбой записи: пакет читается снова, но в отдельную тему сообщение уходит один раз."""
    dead = []
    processor, consumer, sink, _, _ = make_processor(
        engine, failures=1, dead_letter=lambda key, value: dead.append(value)
    )
    batch = [FakeMessage(messages[0], 0), FakeMessage(b"not json", 1)]

    with pytest.raises(ConnectionError):
        processor.process_batch(batch)
    assert dead == []
    assert processor.stats.invalid == 0

    processor.process_batch(batch)

    assert dead == [b"not json"]
    assert processor.stats.invalid == 1
    assert processor.stats.received == 2
    assert consumer.commits == 1
    assert len(sink.rows) == 1


def test_messages_with_transport_error_and_empty_batch(engine, messages):
    processor, consumer, sink, _, _ = make_processor(engine)

    assert processor.process_batch([]) == []
    assert processor.process_batch([FakeMessage(messages[0], 0, error="сбой сети")]) == []
    assert consumer.commits == 0


def test_results_are_published_after_commit(engine, messages):
    published = []
    processor, consumer, _, _, events = make_processor(
        engine, publish=lambda result: (events.append("publish"), published.append(result))
    )

    processor.process_batch(as_batch(messages[:3]))

    assert events == ["write", "commit", "publish", "publish", "publish"]
    assert [r["t_s"] for r in published] == [m["t_s"] for m in messages[:3]]


def test_run_processes_batches_until_stopped(engine, messages):
    processor, consumer, sink, _, _ = make_processor(engine)
    consumer._batches = [as_batch(messages[:10]), as_batch(messages[10:20], start=10)]
    calls = iter([False, False, True])

    processor.run(should_stop=lambda: next(calls))

    assert len(sink.rows) == 20
    assert consumer.commits == 2


# Запись в базу


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, sql, rows):
        if self.conn.fail:
            raise RuntimeError("ошибка базы")
        self.conn.rows.extend(rows)


class FakeConnection:
    def __init__(self, fail=False):
        self.rows, self.fail = [], fail
        self.commits = self.rollbacks = 0

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def test_postgres_sink_writes_batch_in_one_transaction(engine, messages):
    processor, *_ = make_processor(engine)
    results = processor.process_batch(as_batch(messages[:5]))
    conn = FakeConnection()

    PostgresSink(conn).write(results)
    PostgresSink(conn).write([])

    assert conn.commits == 1
    assert len(conn.rows) == 5
    assert conn.rows[0]["vehicle_id"] == "car-1" and conn.rows[0]["session_id"] == "s1"
    assert conn.rows[0]["kafka_offset"] == 0
    sensors = json.loads(conn.rows[0]["sensors"])
    assert set(sensors) == {"stator_winding", "stator_tooth", "stator_yoke"}


def test_postgres_sink_rolls_back_on_error(engine, messages):
    processor, *_ = make_processor(engine)
    results = processor.process_batch(as_batch(messages[:5]))
    conn = FakeConnection(fail=True)

    with pytest.raises(RuntimeError):
        PostgresSink(conn).write(results)

    assert conn.rollbacks == 1 and conn.commits == 0


def test_failed_write_does_not_change_saved_state(engine, messages):
    """Сбой записи второго пакета: состояние после первого пакета не меняется.

    Хранилище в памяти отдает сам объект состояния, поэтому без копии изменения
    неудачного пакета остались бы в нем, и повтор пакета был бы пропущен целиком.
    """
    processor, consumer, sink, inner, _ = make_processor(engine)
    processor.process_batch(as_batch(messages[:10]))
    saved_last_t = inner.get("car-1").last_t
    sink.failures = 1

    with pytest.raises(ConnectionError):
        processor.process_batch(as_batch(messages[10:20], start=10))
    retried = processor.process_batch(as_batch(messages[10:20], start=10))

    assert inner.get("car-1").last_t == messages[19]["t_s"]
    assert saved_last_t == messages[9]["t_s"]
    assert len(retried) == 10
    assert processor.stats.duplicates == 0
    assert len(sink.rows) == 20


def test_message_without_session_goes_to_dead_letter(engine, messages):
    """Без идентификатора сессии повтор старого отсчета не отличить от новой сессии."""
    dead = []
    processor, _, sink, _, _ = make_processor(
        engine, dead_letter=lambda key, value: dead.append(value)
    )
    without_session = {key: value for key, value in messages[0].items() if key != "session_id"}

    processor.process_batch([FakeMessage(without_session, 0), FakeMessage(messages[0], 1)])

    assert processor.stats.invalid == 1
    assert len(dead) == 1
    assert len(sink.rows) == 1


def test_publisher_and_dead_letter_factories():
    class Recorder:
        def __init__(self):
            self.calls = []

        def publish(self, channel, payload):
            self.calls.append(("publish", channel, json.loads(payload)["t_s"]))

        def produce(self, topic, key=None, value=None):
            self.calls.append(("produce", topic, key, value))

        def poll(self, timeout):
            self.calls.append(("poll", timeout))

    client = Recorder()

    redis_publisher(client)({"vehicle_id": "car-1", "t_s": 5.0})
    kafka_dead_letter(client)(b"car-1", b"broken")

    assert client.calls == [
        ("publish", "predictions:car-1", 5.0),
        ("produce", DEAD_LETTER_TOPIC, b"car-1", b"broken"),
        ("poll", 0),
    ]
