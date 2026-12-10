"""Тесты чтения файла, генератора данных и настроек."""

import pandas as pd
import pytest
from psycopg.conninfo import conninfo_to_dict

from src.config import RAW_COLUMNS, TEMPERATURE_SIGNALS, DbSettings, get_db_settings
from src.data.load_raw import validate_header
from src.data.synthetic import generate_dataset, write_csv


def test_validate_header_accepts_dataset_columns(tmp_path):
    path = write_csv(tmp_path / "sample.csv", n_sessions=1, n_rows=10)

    assert validate_header(path) == list(RAW_COLUMNS)


def test_validate_header_keeps_file_order(tmp_path):
    path = tmp_path / "reordered.csv"
    columns = list(reversed(RAW_COLUMNS))
    path.write_text(",".join(columns) + "\n", encoding="utf-8")

    assert validate_header(path) == columns


def test_validate_header_rejects_unknown_column(tmp_path):
    path = tmp_path / "bad.csv"
    columns = list(RAW_COLUMNS[:-1]) + ["profile_id; DROP TABLE raw.measurements"]
    path.write_text(",".join(columns) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Неожиданный заголовок"):
        validate_header(path)


def test_validate_header_rejects_missing_column(tmp_path):
    path = tmp_path / "short.csv"
    path.write_text(",".join(RAW_COLUMNS[:-2]) + "\n", encoding="utf-8")

    with pytest.raises(ValueError):
        validate_header(path)


def test_generate_dataset_shape_and_sessions():
    frame = generate_dataset(n_sessions=3, n_rows=500, seed=5)

    assert list(frame.columns) == list(RAW_COLUMNS)
    assert len(frame) == 1500
    assert sorted(frame["profile_id"].unique()) == [1, 2, 3]
    assert not frame.isna().any().any()


def test_generate_dataset_is_reproducible():
    first = generate_dataset(n_sessions=2, n_rows=200, seed=9)
    second = generate_dataset(n_sessions=2, n_rows=200, seed=9)

    pd.testing.assert_frame_equal(first, second)


def test_generated_temperatures_are_smooth():
    # Температуры меняются плавно: это свойство использует поиск всплесков.
    frame = generate_dataset(n_sessions=1, n_rows=2000, seed=3)

    for name in TEMPERATURE_SIGNALS:
        assert frame[name].diff().abs().max() < 2.0


def test_db_settings_conninfo():
    settings = DbSettings(host="db", port=5433, dbname="motor", user="u", password="p")

    assert settings.conninfo == "host=db port=5433 dbname=motor user=u password=p"


def test_db_settings_conninfo_escapes_special_characters():
    settings = DbSettings(host="db", port=5433, dbname="motor", user="u", password="p w'1")

    assert conninfo_to_dict(settings.conninfo)["password"] == "p w'1"


def test_get_db_settings_reads_environment(monkeypatch):
    monkeypatch.setenv("POSTGRES_HOST", "example")
    monkeypatch.setenv("POSTGRES_PORT", "6000")

    settings = get_db_settings()

    assert settings.host == "example"
    assert settings.port == 6000
