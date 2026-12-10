"""Подменные клиенты внешних сервисов для тестов."""

from __future__ import annotations

from typing import Any, Callable, Iterator


class FakeRedis:
    """Клиент Redis в памяти: строки, хеши, срок жизни ключей и пакеты команд."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.ttl: dict[str, int | None] = {}

    def get(self, key: str) -> str | None:
        return self.strings.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.strings[key] = value
        self.ttl[key] = ex

    def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            found_string = self.strings.pop(key, None) is not None
            found_hash = self.hashes.pop(key, None) is not None
            self.ttl.pop(key, None)
            removed += found_string or found_hash
        return removed

    def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes.setdefault(key, {}).update(mapping)

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    def expire(self, key: str, seconds: int) -> None:
        self.ttl[key] = seconds

    def scan_iter(self, match: str) -> Iterator[str]:
        prefix = match.rstrip("*")
        return iter([key for key in [*self.strings, *self.hashes] if key.startswith(prefix)])

    def pipeline(self) -> "FakePipeline":
        return FakePipeline(self)


class FakePipeline:
    """Пакет команд: копит вызовы и выполняет их по execute."""

    def __init__(self, client: FakeRedis) -> None:
        self._client = client
        self._commands: list[tuple[Callable[..., Any], tuple, dict]] = []

    def __enter__(self) -> "FakePipeline":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self._commands.clear()

    def __getattr__(self, name: str) -> Callable[..., "FakePipeline"]:
        method = getattr(self._client, name)

        def queue(*args: Any, **kwargs: Any) -> "FakePipeline":
            self._commands.append((method, args, kwargs))
            return self

        return queue

    def execute(self) -> list[Any]:
        results = [method(*args, **kwargs) for method, args, kwargs in self._commands]
        self._commands.clear()
        return results
