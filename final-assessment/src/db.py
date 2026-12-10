"""Работа с PostgreSQL: подключение, выполнение SQL-файлов, обмен таблицами с pandas."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Sequence

import pandas as pd
import psycopg

from src.config import get_db_settings

# Размер куска при передаче данных через COPY: 1 МиБ.
COPY_CHUNK_BYTES = 1 << 20


def connect() -> psycopg.Connection:
    """Открывает подключение с параметрами из окружения."""
    return psycopg.connect(get_db_settings().conninfo)


def run_sql_file(conn: psycopg.Connection, path: Path) -> None:
    """Выполняет SQL-файл целиком в одной транзакции."""
    with conn.cursor() as cur:
        cur.execute(path.read_text(encoding="utf-8"))
    conn.commit()


def read_frame(
    conn: psycopg.Connection, query: str, params: Sequence | None = None
) -> pd.DataFrame:
    """Выполняет запрос и возвращает результат как DataFrame."""
    with conn.cursor() as cur:
        cur.execute(query, params)
        columns = [col.name for col in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=columns)


def copy_frame(
    conn: psycopg.Connection, df: pd.DataFrame, table: str, columns: Sequence[str]
) -> int:
    """Записывает DataFrame в таблицу через COPY. Возвращает число строк.

    COPY на порядок быстрее построчных INSERT, что важно для 1,3 млн строк.
    Пропуски передаются пустой строкой и превращаются в NULL.
    """
    if df.empty:
        return 0
    buffer = io.StringIO()
    df.loc[:, list(columns)].to_csv(buffer, index=False, header=False)
    buffer.seek(0)
    column_list = ", ".join(columns)
    with conn.cursor() as cur:
        with cur.copy(f"COPY {table} ({column_list}) FROM STDIN WITH (FORMAT csv)") as copy:
            while chunk := buffer.read(COPY_CHUNK_BYTES):
                copy.write(chunk)
    return len(df)


def read_table_fast(conn: psycopg.Connection, query: str) -> pd.DataFrame:
    """Читает большой результат запроса через COPY.

    В несколько раз быстрее read_frame на таблицах в сотни тысяч строк.
    Запрос подставляется в команду как есть, поэтому передавать сюда можно
    только текст, собранный в коде, без пользовательского ввода.
    """
    buffer = io.BytesIO()
    with conn.cursor() as cur:
        with cur.copy(f"COPY ({query}) TO STDOUT WITH (FORMAT csv, HEADER true)") as copy:
            for chunk in copy:
                buffer.write(chunk)
    buffer.seek(0)
    return pd.read_csv(buffer)
