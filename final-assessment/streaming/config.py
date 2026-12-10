"""Настройки потоковой обработки."""

from __future__ import annotations

import os

TELEMETRY_TOPIC = "telemetry"
# Сюда попадают сообщения, которые не прошли проверку формата.
DEAD_LETTER_TOPIC = "telemetry.dlq"
CONSUMER_GROUP = "virtual-sensor"
TOPIC_PARTITIONS = 3
# Канал Redis, в который обработчик потока публикует прогнозы. К префиксу
# добавляется идентификатор автомобиля, API подписывается на все такие каналы.
PREDICTIONS_CHANNEL = "predictions:"


def kafka_bootstrap() -> str:
    """Адрес брокера Kafka из переменной KAFKA_BOOTSTRAP."""
    return os.getenv("KAFKA_BOOTSTRAP", "localhost:9094")


def ensure_topics(
    bootstrap: str,
    telemetry_topic: str = TELEMETRY_TOPIC,
    dead_letter_topic: str = DEAD_LETTER_TOPIC,
    partitions: int = TOPIC_PARTITIONS,
) -> None:
    """Создает основную тему и тему некорректных сообщений, если их еще нет."""
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": bootstrap})
    existing = set(admin.list_topics(timeout=10).topics)
    wanted = [
        NewTopic(telemetry_topic, num_partitions=partitions, replication_factor=1),
        NewTopic(dead_letter_topic, num_partitions=1, replication_factor=1),
    ]
    missing = [topic for topic in wanted if topic.topic not in existing]
    if not missing:
        return
    for future in admin.create_topics(missing).values():
        future.result(timeout=30)
