"""Загрузка исходного CSV-файла в слой raw."""

from __future__ import annotations

from pathlib import Path

import psycopg

from src.config import RAW_COLUMNS
from src.db import COPY_CHUNK_BYTES


def validate_header(path: Path) -> list[str]:
    """Проверяет заголовок файла и возвращает столбцы в порядке файла.

    Имена столбцов потом подставляются в SQL, поэтому допускаются только
    известные имена из RAW_COLUMNS.
    """
    with path.open("r", encoding="utf-8") as file:
        header = [name.strip() for name in file.readline().split(",")]

    expected = set(RAW_COLUMNS)
    actual = set(header)
    if actual != expected or len(header) != len(RAW_COLUMNS):
        missing = sorted(expected - actual)
        extra = sorted(actual - expected)
        raise ValueError(
            f"Неожиданный заголовок файла {path.name}: не хватает {missing}, лишние {extra}"
        )
    return header


def load_csv(conn: psycopg.Connection, path: Path, truncate: bool = True) -> int:
    """Загружает файл в raw.measurements через COPY. Возвращает число строк в таблице.

    Файл читается кусками и не загружается в память целиком.
    При truncate=True таблица перед загрузкой очищается, чтобы повторный
    запуск не создавал дубликаты.
    """
    columns = validate_header(path)
    column_list = ", ".join(columns)

    with conn.cursor() as cur:
        if truncate:
            cur.execute("TRUNCATE raw.measurements RESTART IDENTITY")
        copy_sql = (
            f"COPY raw.measurements ({column_list}) FROM STDIN WITH (FORMAT csv, HEADER true)"
        )
        with path.open("rb") as file, cur.copy(copy_sql) as copy:
            while chunk := file.read(COPY_CHUNK_BYTES):
                copy.write(chunk)
        cur.execute("SELECT count(*) FROM raw.measurements")
        total = cur.fetchone()[0]
    conn.commit()
    return total
