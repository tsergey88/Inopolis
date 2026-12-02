"""Общие настройки тестов."""

import os

import psycopg
import pytest

from src.config import get_db_settings

TEST_DB_NAME = "motor_test"


@pytest.fixture(scope="session")
def test_database():
    """Отдельная база для интеграционных тестов.

    Тесты очищают таблицы слоев, поэтому работают в базе motor_test,
    а не в рабочей базе с загруженным датасетом.
    Если PostgreSQL недоступен, интеграционные тесты пропускаются.
    """
    settings = get_db_settings()
    try:
        admin = psycopg.connect(settings.conninfo, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        pytest.skip("PostgreSQL недоступен, интеграционные тесты пропущены")

    with admin, admin.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (TEST_DB_NAME,))
        if cur.fetchone() is None:
            cur.execute(f"CREATE DATABASE {TEST_DB_NAME}")

    previous = os.environ.get("POSTGRES_DB")
    os.environ["POSTGRES_DB"] = TEST_DB_NAME
    yield TEST_DB_NAME
    if previous is None:
        os.environ.pop("POSTGRES_DB", None)
    else:
        os.environ["POSTGRES_DB"] = previous
