"""Локальное (offline) хранилище признаков в PostgreSQL.

Путь данных: raw -> cleaned -> enriched -> features (ETL-конвейер проекта),
затем SQL-функция feature_store.backfill_session переносит ключевые признаки
в историю хранилища, добавляя оконные признаки и запас до предела изоляции.
"""

from __future__ import annotations

from typing import NamedTuple, Sequence

import pandas as pd
import psycopg

from src.config import SQL_DIR
from src.db import read_frame, run_sql_file

# Предельная температура изоляции обмотки, °C. По IEC 60085 номер класса
# изоляции и есть его предельная температура. Класс обмотки стендового двигателя
# в описании датасета не указан. Принят класс 155 (F): это наименьший класс,
# который выше наибольшей температуры обмотки в данных (141 °C).
INSULATION_LIMIT_C = 155.0
DEFAULT_STEP_S = 10.0


class FeatureSpec(NamedTuple):
    """Запись реестра признаков. Порядок полей совпадает со столбцами feature_registry."""

    name: str
    description: str
    unit: str
    source: str
    used_by_model: bool


FROM_LAYER = "слой features"
FROM_SQL_WINDOW = "оконная функция SQL"
FROM_MAGNET_CATALOGS = "каталоги производителей магнитов"

FEATURES: tuple[FeatureSpec, ...] = (
    FeatureSpec("coolant", "Температура охлаждающей жидкости", "°C", "сигнал", True),
    FeatureSpec("ambient", "Температура воздуха", "°C", "сигнал", True),
    FeatureSpec(
        "coolant_ewma_1200s", "Температура жидкости, среднее за 20 минут", "°C", FROM_LAYER, True
    ),
    FeatureSpec(
        "i_s_sq_ewma_300s",
        "Квадрат тока, среднее за 5 минут: потери в меди",
        "А²",
        FROM_LAYER,
        True,
    ),
    FeatureSpec("i_s_sq_ewma_1200s", "Квадрат тока, среднее за 20 минут", "А²", FROM_LAYER, True),
    FeatureSpec(
        "speed_sq_ewma_1200s",
        "Квадрат оборотов, среднее за 20 минут: потери в стали",
        "(тыс. об/мин)²",
        FROM_LAYER,
        True,
    ),
    FeatureSpec("u_s_ewma_1200s", "Модуль напряжения, среднее за 20 минут", "В", FROM_LAYER, True),
    FeatureSpec(
        "mech_power_kw_ewma_300s",
        "Механическая мощность, среднее за 5 минут",
        "кВт",
        FROM_LAYER,
        True,
    ),
    FeatureSpec(
        "load_avg_300s",
        "Средняя механическая мощность за последние 5 минут",
        "кВт",
        FROM_SQL_WINDOW,
        False,
    ),
    FeatureSpec(
        "winding_rate_c_per_min",
        "Скорость изменения температуры обмотки за минуту",
        "°C/мин",
        FROM_SQL_WINDOW,
        False,
    ),
    FeatureSpec(
        "winding_margin_c",
        "Запас температуры обмотки до предела класса изоляции",
        "°C",
        "предел класса по IEC 60085",
        False,
    ),
    FeatureSpec(
        "magnet_margin_c",
        "Запас температуры ротора до предела магнитов",
        "°C",
        FROM_MAGNET_CATALOGS,
        False,
    ),
    FeatureSpec(
        "remanence_loss_pct",
        "Потеря остаточной индукции магнитов относительно 20 °C",
        "%",
        FROM_MAGNET_CATALOGS,
        False,
    ),
)
FEATURE_NAMES: tuple[str, ...] = tuple(spec.name for spec in FEATURES)
MODEL_FEATURE_NAMES: tuple[str, ...] = tuple(spec.name for spec in FEATURES if spec.used_by_model)


def entity_id(profile_id: int) -> str:
    """Имя сущности хранилища для сессии записи."""
    return f"session-{profile_id}"


def init_store(conn: psycopg.Connection) -> None:
    """Создает таблицы и функции хранилища, обновляет реестр признаков."""
    run_sql_file(conn, SQL_DIR / "feature_store.sql")
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO feature_store.feature_registry (name, description, unit, source, used_by_model)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (name) DO UPDATE SET
                description = EXCLUDED.description, unit = EXCLUDED.unit,
                source = EXCLUDED.source, used_by_model = EXCLUDED.used_by_model,
                updated_at = now()
            """,
            FEATURES,
        )
    conn.commit()


def backfill(
    conn: psycopg.Connection,
    profiles: Sequence[int] | None = None,
    step_s: float = DEFAULT_STEP_S,
    insulation_limit: float = INSULATION_LIMIT_C,
    magnet_series: str | None = None,
) -> dict[int, int]:
    """Заполняет историю признаков SQL-функциями. Возвращает число строк по сессиям.

    magnet_series: температурный класс магнитов из таблицы feature_store.magnet_series.
    Если не задан, показатели магнитов остаются пустыми.
    """
    with conn.cursor() as cur:
        if profiles is None:
            cur.execute(
                "SELECT profile_id, rows_written FROM feature_store.backfill_all(%s, %s, %s)",
                (step_s, insulation_limit, magnet_series),
            )
            written = {int(profile): int(rows) for profile, rows in cur.fetchall()}
        else:
            written = {}
            for profile in profiles:
                cur.execute(
                    "SELECT feature_store.backfill_session(%s, %s, %s, %s)",
                    (profile, step_s, insulation_limit, magnet_series),
                )
                written[int(profile)] = int(cur.fetchone()[0])
    conn.commit()
    return written


def get_historical_features(
    conn: psycopg.Connection, entity: str, as_of_s: float, names: Sequence[str] | None = None
) -> dict[str, float] | None:
    """Значения признаков сущности на заданный момент времени."""
    frame = read_frame(conn, "SELECT * FROM feature_store.get_as_of(%s, %s)", (entity, as_of_s))
    if frame.empty:
        return None
    row = frame.iloc[0]
    selected = check_feature_names(names)
    result = {name: None if pd.isna(row[name]) else float(row[name]) for name in selected}
    result["event_time_s"] = float(row["event_time_s"])
    return result


def get_training_frame(
    conn: psycopg.Connection, entities: Sequence[str], names: Sequence[str] | None = None
) -> pd.DataFrame:
    """История признаков для набора сущностей: основа обучающей выборки.

    По умолчанию отдаются только признаки модели. Признаки, которые не входят
    в модель, можно запросить явно; часть из них, например запас до предела
    магнитов, вычислена из температуры ротора, то есть из цели модели.
    """
    selected = check_feature_names(names) if names is not None else list(MODEL_FEATURE_NAMES)
    columns = ", ".join(["entity_id", "event_time_s", *selected])
    return read_frame(
        conn,
        f"SELECT {columns} FROM feature_store.thermal_state "
        "WHERE entity_id = ANY(%s) ORDER BY entity_id, event_time_s",
        (list(entities),),
    )


def check_feature_names(names: Sequence[str] | None) -> list[str]:
    """Проверяет имена признаков по реестру; None означает все признаки.

    Имена потом подставляются в SQL, поэтому неизвестное имя это ошибка.
    """
    if names is None:
        return list(FEATURE_NAMES)
    unknown = [name for name in names if name not in FEATURE_NAMES]
    if unknown:
        raise KeyError(f"Неизвестные признаки: {unknown}")
    return list(names)
