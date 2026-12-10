"""Хранилища состояния автомобилей и сервис, который связывает их с ядром.

В памяти процесса состояние живет в тестах и при локальном запуске без Redis.
В Redis оно живет в рабочей схеме: тогда любой экземпляр API или обработчика
потока может продолжить работу с автомобилем после перезапуска или
перераспределения разделов Kafka.
"""

from __future__ import annotations

import json
from typing import Any, Mapping, Protocol

from src.serving.engine import Engine, VehicleState

STATE_PREFIX = "vehicle_state:"
# Состояние автомобиля, от которого сутки нет данных, удаляется.
STATE_TTL_S = 24 * 3600


class StateStore(Protocol):
    """Хранилище состояния автомобилей по идентификатору."""

    def get(self, vehicle_id: str) -> VehicleState | None: ...
    def set(self, vehicle_id: str, state: VehicleState) -> None: ...
    def delete(self, vehicle_id: str) -> bool: ...
    def list_ids(self) -> list[str]: ...


class InMemoryStateStore:
    """Состояние в памяти процесса."""

    def __init__(self) -> None:
        self._states: dict[str, VehicleState] = {}

    def get(self, vehicle_id: str) -> VehicleState | None:
        return self._states.get(vehicle_id)

    def set(self, vehicle_id: str, state: VehicleState) -> None:
        self._states[vehicle_id] = state

    def delete(self, vehicle_id: str) -> bool:
        return self._states.pop(vehicle_id, None) is not None

    def list_ids(self) -> list[str]:
        return sorted(self._states)


class RedisStateStore:
    """Состояние в Redis в виде JSON."""

    def __init__(self, client: Any, ttl_s: int = STATE_TTL_S) -> None:
        self._client = client
        self._ttl_s = ttl_s

    def get(self, vehicle_id: str) -> VehicleState | None:
        raw = self._client.get(STATE_PREFIX + vehicle_id)
        return VehicleState.from_dict(json.loads(raw)) if raw else None

    def set(self, vehicle_id: str, state: VehicleState) -> None:
        self._client.set(STATE_PREFIX + vehicle_id, json.dumps(state.to_dict()), ex=self._ttl_s)

    def delete(self, vehicle_id: str) -> bool:
        return bool(self._client.delete(STATE_PREFIX + vehicle_id))

    def list_ids(self) -> list[str]:
        # scan_iter обходит ключи порциями и не блокирует Redis, в отличие от keys.
        keys = self._client.scan_iter(match=STATE_PREFIX + "*")
        names = (key.decode() if isinstance(key, bytes) else key for key in keys)
        return sorted(name[len(STATE_PREFIX) :] for name in names)


class BufferedStateStore:
    """Откладывает запись состояния до явной команды.

    Нужен обработчику потока: состояние автомобилей сохраняется только после
    того, как результаты пакета записаны в базу. Если запись не удалась,
    накопленные изменения отбрасываются, и пакет обрабатывается заново
    с прежнего состояния.
    """

    def __init__(self, inner: StateStore) -> None:
        self._inner = inner
        self._pending: dict[str, VehicleState] = {}

    def get(self, vehicle_id: str) -> VehicleState | None:
        if vehicle_id in self._pending:
            return self._pending[vehicle_id]
        state = self._inner.get(vehicle_id)
        # Отдается копия: ядро меняет состояние на месте, и без копии изменения
        # пакета попали бы в хранилище в памяти до flush, а discard их бы не откатил.
        return None if state is None else VehicleState.from_dict(state.to_dict())

    def set(self, vehicle_id: str, state: VehicleState) -> None:
        self._pending[vehicle_id] = state

    def delete(self, vehicle_id: str) -> bool:
        self._pending.pop(vehicle_id, None)
        return self._inner.delete(vehicle_id)

    def list_ids(self) -> list[str]:
        return sorted(set(self._inner.list_ids()) | set(self._pending))

    def flush(self) -> int:
        """Записывает накопленные состояния в хранилище."""
        count = len(self._pending)
        for vehicle_id, state in self._pending.items():
            self._inner.set(vehicle_id, state)
        self._pending.clear()
        return count

    def discard(self) -> None:
        """Отбрасывает накопленные изменения."""
        self._pending.clear()


class InferenceService:
    """Обрабатывает отсчеты: достает состояние автомобиля, считает ответ, сохраняет состояние."""

    def __init__(self, engine: Engine, store: StateStore) -> None:
        self.engine = engine
        self.store = store

    def handle(self, sample: Mapping[str, Any]) -> dict[str, Any] | None:
        """Возвращает ответ или None, если отсчет оказался повторной доставкой."""
        vehicle_id = sample["vehicle_id"]
        state = self.store.get(vehicle_id) or self.engine.new_state()
        result, state = self.engine.process(state, sample)
        if result is not None:
            self.store.set(vehicle_id, state)
        return result

    def reset(self, vehicle_id: str) -> bool:
        """Забывает автомобиль: следующая сессия начнется с чистого состояния."""
        return self.store.delete(vehicle_id)

    def vehicles(self) -> list[dict[str, Any]]:
        """Автомобили, по которым сервис хранит состояние, с описанием."""
        result = []
        for vehicle_id in self.store.list_ids():
            state = self.store.get(vehicle_id)
            if state is None:
                continue
            result.append(
                {
                    "vehicle_id": vehicle_id,
                    "description": state.description,
                    "session_id": state.session_id,
                    "last_t_s": state.last_t,
                }
            )
        return result
