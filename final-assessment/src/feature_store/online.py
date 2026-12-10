"""Оперативное (online) хранилище признаков в Redis.

Хранит последние значения признаков каждой сущности. Чтение одного ключа
занимает доли миллисекунды, поэтому признаки можно получать в момент запроса,
не обращаясь к PostgreSQL. Сервис оценки ротора сейчас считает признаки сам
из потока сигналов; хранилище дает интерфейс чтения для других потребителей.

Запись: материализация из локального хранилища (представление feature_store.latest).
Чтение: класс OnlineFeatureStore.
"""

from __future__ import annotations

from typing import Any, Sequence

import pandas as pd
import psycopg

from src.db import read_frame
from src.feature_store.offline import FEATURE_NAMES, check_feature_names

KEY_PREFIX = "fs:thermal_state:"
# Значения старше недели считаются устаревшими и удаляются.
DEFAULT_TTL_S = 7 * 24 * 3600


def materialize(conn: psycopg.Connection, client: Any, ttl_s: int = DEFAULT_TTL_S) -> int:
    """Переносит последние значения признаков из PostgreSQL в Redis.

    Прежние значения сущности заменяются целиком, все команды уходят одним
    пакетом. Возвращает число записанных сущностей.
    """
    latest = read_frame(conn, "SELECT * FROM feature_store.latest")
    with client.pipeline() as pipe:
        for row in latest.to_dict("records"):
            values = {name: row[name] for name in FEATURE_NAMES if pd.notna(row[name])}
            values["event_time_s"] = row["event_time_s"]
            key = KEY_PREFIX + row["entity_id"]
            pipe.delete(key)
            pipe.hset(key, mapping={name: repr(float(value)) for name, value in values.items()})
            pipe.expire(key, ttl_s)
        pipe.execute()
    return len(latest)


class OnlineFeatureStore:
    """Чтение признаков из Redis."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def get_features(
        self, entity: str, names: Sequence[str] | None = None
    ) -> dict[str, float] | None:
        """Последние значения признаков сущности или None, если сущности нет.

        names ограничивает набор признаков. В ответ всегда добавляется
        event_time_s: момент, к которому относятся значения.
        """
        if names is not None:
            check_feature_names(names)
        stored = self._client.hgetall(KEY_PREFIX + entity)
        if not stored:
            return None
        decoded = {
            (key.decode() if isinstance(key, bytes) else key): float(value)
            for key, value in stored.items()
        }
        selected = list(names) if names is not None else [n for n in FEATURE_NAMES if n in decoded]
        result = {name: decoded[name] for name in selected if name in decoded}
        result["event_time_s"] = decoded["event_time_s"]
        return result

    def get_many(
        self, entities: Sequence[str], names: Sequence[str] | None = None
    ) -> dict[str, dict[str, float] | None]:
        """Признаки для нескольких сущностей."""
        return {entity: self.get_features(entity, names) for entity in entities}

    def list_entities(self) -> list[str]:
        """Сущности, для которых есть значения."""
        keys = self._client.scan_iter(match=KEY_PREFIX + "*")
        names = (key.decode() if isinstance(key, bytes) else key for key in keys)
        return sorted(name[len(KEY_PREFIX) :] for name in names)
