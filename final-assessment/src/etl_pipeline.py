"""ETL-конвейер: файл -> raw -> cleaned -> enriched -> features.

Запуск:
    python -m src.etl_pipeline --csv data/raw/measures_v2.csv
    python -m src.etl_pipeline --skip-load      # пересчитать слои без загрузки файла

Сессии обрабатываются по одной, поэтому весь датасет в память не загружается.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path

import psycopg

from src.config import RAW_SIGNALS, SQL_DIR
from src.data.clean import CleaningReport, clean_session
from src.data.load_raw import load_csv
from src.db import connect, copy_frame, read_frame, run_sql_file
from src.features.build import (
    KEY_COLUMNS,
    TARGET_COLUMNS,
    build_features,
    feature_names,
    features_ddl,
)

CLEANED_COLUMNS = list(KEY_COLUMNS) + list(RAW_SIGNALS)
FEATURE_COLUMNS = list(KEY_COLUMNS) + feature_names() + list(TARGET_COLUMNS)


def init_schema(conn: psycopg.Connection) -> None:
    """Создает схемы и таблицы всех слоев, если их еще нет."""
    run_sql_file(conn, SQL_DIR / "schema.sql")
    with conn.cursor() as cur:
        cur.execute(features_ddl())
    conn.commit()


def list_profiles(conn: psycopg.Connection, table: str) -> list[int]:
    """Номера сессий, которые есть в таблице."""
    frame = read_frame(
        conn,
        f"SELECT DISTINCT profile_id FROM {table} "
        "WHERE profile_id IS NOT NULL ORDER BY profile_id",
    )
    return [int(value) for value in frame["profile_id"]]


def run_cleaning(conn: psycopg.Connection) -> list[CleaningReport]:
    """Слой cleaned: очищает каждую сессию и ведет журнал исправлений."""
    signal_list = ", ".join(RAW_SIGNALS)
    reports: list[CleaningReport] = []
    with conn.cursor() as cur:
        cur.execute("TRUNCATE cleaned.measurements, cleaned.cleaning_log")

    for profile_id in list_profiles(conn, "raw.measurements"):
        raw = read_frame(
            conn,
            f"SELECT row_id, profile_id, {signal_list} FROM raw.measurements "
            "WHERE profile_id = %s ORDER BY row_id",
            (profile_id,),
        )
        cleaned, report = clean_session(raw)
        copy_frame(conn, cleaned, "cleaned.measurements", CLEANED_COLUMNS)
        log = report.as_dict()
        with conn.cursor() as cur:
            cur.execute(
                f"INSERT INTO cleaned.cleaning_log ({', '.join(log)}) "
                f"VALUES ({', '.join(['%s'] * len(log))})",
                list(log.values()),
            )
        reports.append(report)
    conn.commit()
    return reports


def run_enrichment(conn: psycopg.Connection) -> None:
    """Слой enriched: вычисляемые величины и сводка по сессиям, считаются в SQL."""
    run_sql_file(conn, SQL_DIR / "layers.sql")


def run_features(conn: psycopg.Connection) -> int:
    """Слой features: признаки со сглаживанием для каждой сессии."""
    total = 0
    with conn.cursor() as cur:
        cur.execute("TRUNCATE features.motor_features")
    for profile_id in list_profiles(conn, "enriched.measurements"):
        enriched = read_frame(
            conn,
            "SELECT * FROM enriched.measurements WHERE profile_id = %s ORDER BY step",
            (profile_id,),
        )
        features = build_features(enriched)
        total += copy_frame(conn, features, "features.motor_features", FEATURE_COLUMNS)
    conn.commit()
    return total


def run_pipeline(conn: psycopg.Connection, csv_path: Path | None) -> dict[str, int]:
    """Выполняет все шаги и возвращает число строк по слоям."""
    counts: dict[str, int] = {}
    init_schema(conn)

    if csv_path is not None:
        started = time.perf_counter()
        counts["raw"] = load_csv(conn, csv_path)
        print(f"raw: {counts['raw']} строк, {time.perf_counter() - started:.1f} с")

    started = time.perf_counter()
    reports = run_cleaning(conn)
    counts["cleaned"] = sum(report.rows_out for report in reports)
    dropped = sum(report.rows_dropped for report in reports)
    fixed = sum(report.interpolated for report in reports)
    print(
        f"cleaned: {counts['cleaned']} строк, восстановлено значений {fixed}, "
        f"удалено строк {dropped}, {time.perf_counter() - started:.1f} с"
    )

    started = time.perf_counter()
    run_enrichment(conn)
    print(f"enriched: готово, {time.perf_counter() - started:.1f} с")

    started = time.perf_counter()
    counts["features"] = run_features(conn)
    print(f"features: {counts['features']} строк, {time.perf_counter() - started:.1f} с")
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="ETL-конвейер проекта")
    parser.add_argument("--csv", type=Path, help="путь к файлу measures_v2.csv")
    parser.add_argument(
        "--skip-load", action="store_true", help="не загружать файл, пересчитать слои"
    )
    args = parser.parse_args()
    if args.csv is None and not args.skip_load:
        parser.error("укажите --csv или --skip-load")

    with connect() as conn:
        run_pipeline(conn, None if args.skip_load else args.csv)


if __name__ == "__main__":
    main()
