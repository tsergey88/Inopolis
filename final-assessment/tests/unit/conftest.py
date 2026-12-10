"""Общие данные unit-тестов: выгруженные модели и поток сообщений из примера сессии."""

import pytest

from src.serving.engine import Engine
from streaming.simulator import load_sample, to_messages


@pytest.fixture(scope="session")
def engine() -> Engine:
    return Engine.load()


@pytest.fixture(scope="session")
def messages() -> list[dict]:
    """Сорок минут реальной сессии, каждый десятый отсчет, без идентификатора сессии."""
    return list(to_messages(load_sample(), "car-1"))[::10]
