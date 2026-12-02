"""Тесты очистки одной сессии."""

import numpy as np
import pandas as pd
import pytest

from src.config import RAW_SIGNALS, SAMPLE_PERIOD_S
from src.data.clean import _interpolate_short_gaps, clean_session
from src.data.synthetic import generate_session


@pytest.fixture
def session() -> pd.DataFrame:
    """Чистая синтетическая сессия с ключом строки."""
    frame = generate_session(profile_id=7, n_rows=300, seed=1)
    frame.insert(0, "row_id", np.arange(1000, 1000 + len(frame)))
    return frame


def test_clean_session_keeps_clean_data(session):
    cleaned, report = clean_session(session)

    assert len(cleaned) == len(session)
    assert report.rows_in == report.rows_out == len(session)
    assert report.out_of_range == report.spikes == report.rows_dropped == 0
    np.testing.assert_allclose(cleaned[list(RAW_SIGNALS)], session[list(RAW_SIGNALS)])


def test_clean_session_adds_time_axis(session):
    cleaned, _ = clean_session(session)

    assert list(cleaned["step"]) == list(range(len(session)))
    assert cleaned["t_s"].iloc[-1] == pytest.approx((len(session) - 1) * SAMPLE_PERIOD_S)


def test_clean_session_removes_duplicate_rows(session):
    doubled = pd.concat([session, session.iloc[10:20]], ignore_index=True)

    cleaned, report = clean_session(doubled)

    assert report.duplicates_removed == 10
    assert len(cleaned) == len(session)
    assert cleaned["row_id"].is_unique


def test_clean_session_fixes_out_of_range_value(session):
    session.loc[50, "pm"] = 999.0

    cleaned, report = clean_session(session)

    assert report.out_of_range == 1
    assert report.interpolated == 1
    assert len(cleaned) == len(session)
    expected = (session.loc[49, "pm"] + session.loc[51, "pm"]) / 2
    assert cleaned.loc[50, "pm"] == pytest.approx(expected)


def test_clean_session_fixes_temperature_spike(session):
    original = session.loc[100, "stator_winding"]
    session.loc[100, "stator_winding"] = original + 40.0

    cleaned, report = clean_session(session)

    assert report.spikes == 1
    assert cleaned.loc[100, "stator_winding"] == pytest.approx(original, abs=1.0)


def test_clean_session_fixes_glitch_of_several_samples(session):
    """Провал показаний длиной в несколько отсчетов, как у датчика жидкости в датасете."""
    original = session.loc[150:155, "coolant"].copy()
    session.loc[150:155, "coolant"] -= 20.0

    cleaned, report = clean_session(session)

    assert report.spikes == 6
    assert report.rows_dropped == 0
    np.testing.assert_allclose(cleaned.loc[150:155, "coolant"], original, atol=0.5)


def test_clean_session_keeps_slow_temperature_change(session):
    """Плавный прогрев на 30 градусов за две минуты сбоем не считается."""
    session["pm"] = session["pm"] + np.linspace(0.0, 30.0, len(session))

    _, report = clean_session(session)

    assert report.spikes == 0


def test_clean_session_interpolates_short_gap(session):
    session.loc[30:32, "coolant"] = np.nan

    cleaned, report = clean_session(session)

    assert report.interpolated == 3
    assert report.rows_dropped == 0
    assert not cleaned["coolant"].isna().any()


def test_clean_session_drops_long_gap_and_keeps_time(session):
    session.loc[100:149, "torque"] = np.nan

    cleaned, report = clean_session(session, max_gap=10)

    assert report.rows_dropped == 50
    assert len(cleaned) == len(session) - 50
    # Разрыв во времени сохраняется: после строки 99 идет строка 150.
    steps = cleaned["step"].to_numpy()
    assert 99 in steps and 150 in steps and 120 not in steps


def test_clean_session_drops_missing_at_edges(session):
    session.loc[0, "ambient"] = np.nan

    cleaned, report = clean_session(session)

    assert report.rows_dropped == 1
    assert cleaned["step"].iloc[0] == 1


def test_clean_session_counts_repeated_rows(session):
    session.loc[11, list(RAW_SIGNALS)] = session.loc[10, list(RAW_SIGNALS)].to_numpy()

    cleaned, report = clean_session(session)

    assert report.repeated_rows == 1
    assert len(cleaned) == len(session)


def test_clean_session_empty_frame(session):
    cleaned, report = clean_session(session.iloc[0:0])

    assert cleaned.empty
    assert report.rows_in == report.rows_out == 0


def test_interpolate_short_gaps_leaves_long_gap_empty():
    series = pd.Series([1.0, np.nan, 3.0, np.nan, np.nan, np.nan, 7.0])

    filled = _interpolate_short_gaps(series, max_gap=2)

    assert filled.iloc[1] == pytest.approx(2.0)
    assert filled.iloc[3:6].isna().all()


def test_report_as_dict_matches_log_columns(session):
    _, report = clean_session(session)

    assert set(report.as_dict()) == {
        "profile_id",
        "rows_in",
        "duplicates_removed",
        "repeated_rows",
        "out_of_range",
        "spikes",
        "interpolated",
        "rows_dropped",
        "rows_out",
    }
