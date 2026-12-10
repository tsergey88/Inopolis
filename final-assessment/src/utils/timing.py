"""Замер времени выполнения шагов в скриптах."""

from __future__ import annotations

import time
from typing import Any


class Stopwatch:
    """Контекстный менеджер: после выхода из блока seconds содержит его длительность."""

    def __init__(self) -> None:
        self.seconds = 0.0
        self._started = 0.0

    def __enter__(self) -> "Stopwatch":
        self._started = time.perf_counter()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.seconds = time.perf_counter() - self._started
