"""Интеграционный тест конвейера на настоящем PostgreSQL."""

import numpy as np
import pandas as pd
import pytest

from src.config import RAW_SIGNALS
from src.data.synthetic import generate_dataset
from src.db import connect, read_frame
from src.etl_pipeline import main, run_pipeline
from src.features.build import DERIVED_SIGNALS, build_features, derived_signals, feature_names

pytestmark = pytest.mark.integration

N_SESSIONS = 3
N_ROWS = 600


@pytest.fixture(scope="module")
def csv_path(tmp_path_factory):
    """Синтетический файл с известными дефектами."""
    frame = generate_dataset(n_sessions=N_SESSIONS, n_rows=N_ROWS, seed=11)
    frame.loc[50, "pm"] = 999.0                    # значение вне границ
    frame.loc[120, "stator_winding"] += 40.0       # всплеск температуры
    frame.loc[200:202, "coolant"] = np.nan         # короткий пропуск
    frame.loc[700:739, "torque"] = np.nan          # длинный пропуск во второй сессии
    frame.loc[300, ["motor_speed", "i_d"]] = 1e-200  # исчезающе малые значения
    path = tmp_path_factory.mktemp("data") / "measures.csv"
    frame.to_csv(path, index=False)
    return path


@pytest.fixture(scope="module")
def pipeline(test_database, csv_path):
    """Прогоняет конвейер один раз для всех тестов модуля."""
    with connect() as conn:
        counts = run_pipeline(conn, csv_path)
        yield conn, counts


def test_layer_row_counts(pipeline):
    conn, counts = pipeline
    total = N_SESSIONS * N_ROWS

    assert counts["raw"] == total
    # Удалены только 40 строк длинного пропуска.
    assert counts["cleaned"] == total - 40
    assert counts["features"] == total - 40
    enriched = read_frame(conn, "SELECT count(*) AS n FROM enriched.measurements")
    assert enriched["n"].iloc[0] == total - 40


def test_cleaning_log(pipeline):
    conn, _ = pipeline
    log = read_frame(conn, "SELECT * FROM cleaned.cleaning_log ORDER BY profile_id")

    assert list(log["profile_id"]) == [1, 2, 3]
    assert log["out_of_range"].sum() == 1
    assert log["spikes"].sum() == 1
    assert log["rows_dropped"].sum() == 40
    # Одно значение вне границ, один всплеск и три пропуска.
    assert log["interpolated"].sum() == 5


def test_cleaned_layer_has_no_defects(pipeline):
    conn, _ = pipeline
    cleaned = read_frame(conn, "SELECT * FROM cleaned.measurements")

    assert not cleaned[list(RAW_SIGNALS)].isna().any().any()
    assert cleaned["pm"].max() < 250


def test_enriched_sql_matches_python_formulas(pipeline):
    """Формулы слоя enriched в SQL совпадают с функцией derived_signals."""
    conn, _ = pipeline
    enriched = read_frame(conn, "SELECT * FROM enriched.measurements ORDER BY row_id")

    expected = derived_signals(enriched)
    for name in DERIVED_SIGNALS:
        np.testing.assert_allclose(enriched[name], expected[name], rtol=1e-9, atol=1e-9)


def test_features_layer_matches_python_builder(pipeline):
    """Таблица признаков совпадает с пересчетом из слоя cleaned."""
    conn, _ = pipeline
    stored = read_frame(
        conn, "SELECT * FROM features.motor_features WHERE profile_id = 2 ORDER BY step"
    )
    cleaned = read_frame(
        conn, "SELECT * FROM cleaned.measurements WHERE profile_id = 2 ORDER BY step"
    )

    expected = build_features(cleaned)
    names = feature_names()
    np.testing.assert_allclose(stored[names], expected[names], rtol=1e-9, atol=1e-9)


def test_sessions_summary(pipeline):
    conn, _ = pipeline
    sessions = read_frame(conn, "SELECT * FROM enriched.sessions ORDER BY profile_id")

    assert list(sessions["n_rows"]) == [N_ROWS, N_ROWS - 40, N_ROWS]
    assert (sessions["pm_max"] >= sessions["pm_mean"]).all()


def test_pipeline_is_idempotent(pipeline, csv_path):
    """Повторный запуск не создает дубликатов."""
    conn, first = pipeline

    second = run_pipeline(conn, csv_path)

    assert second == first


def test_cli_recalculates_layers_without_loading(pipeline, monkeypatch):
    conn, counts = pipeline
    conn.commit()
    monkeypatch.setattr("sys.argv", ["etl_pipeline", "--skip-load"])

    main()

    features = read_frame(conn, "SELECT count(*) AS n FROM features.motor_features")
    assert features["n"].iloc[0] == counts["features"]


def test_load_features_reads_whole_layer(pipeline):
    """Быстрое чтение слоя признаков дает те же данные, что обычный запрос."""
    from src.models.dataset import load_features

    conn, counts = pipeline
    fast = load_features(conn)
    slow = read_frame(conn, "SELECT * FROM features.motor_features ORDER BY profile_id, step")

    assert len(fast) == counts["features"]
    assert list(fast.columns) == list(slow.columns)
    np.testing.assert_allclose(fast[feature_names()], slow[feature_names()], rtol=1e-12)
