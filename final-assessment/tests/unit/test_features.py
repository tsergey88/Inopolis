"""Тесты расчета признаков."""

import math

import numpy as np
import pandas as pd
import pytest

from src.config import PROJECT_ROOT, RAW_SIGNALS, SAMPLE_PERIOD_S
from src.data.synthetic import generate_session
from src.features.build import (
    EWMA_SIGNALS,
    INSTANT_FEATURES,
    TARGET_COLUMNS,
    TIME_CONSTANTS_S,
    FeatureState,
    build_features,
    derived_signals,
    ewma_alpha,
    ewma_batch,
    ewma_name,
    feature_names,
    features_ddl,
)


@pytest.fixture
def session() -> pd.DataFrame:
    frame = generate_session(profile_id=3, n_rows=400, seed=2)
    frame.insert(0, "row_id", np.arange(len(frame)))
    frame["step"] = np.arange(len(frame))
    frame["t_s"] = frame["step"] * SAMPLE_PERIOD_S
    return frame


def test_feature_names_are_unique_and_complete():
    names = feature_names()

    assert len(names) == len(set(names))
    assert len(names) == len(INSTANT_FEATURES) + len(EWMA_SIGNALS) * len(TIME_CONSTANTS_S)
    assert ewma_name("i_s", 300.0) == "i_s_ewma_300s"
    assert "i_s_ewma_300s" in names


def test_features_do_not_use_dq_components():
    # Составляющие по осям d и q недоступны в автомобиле и в признаки не входят.
    for name in feature_names():
        assert not name.startswith(("i_d", "i_q", "u_d", "u_q"))


def test_derived_signals_scalar_values():
    values = derived_signals(
        {"i_d": -3.0, "i_q": 4.0, "u_d": 6.0, "u_q": 8.0, "motor_speed": -3000.0, "torque": 100.0}
    )

    assert values["i_s"] == pytest.approx(5.0)
    assert values["i_s_sq"] == pytest.approx(25.0)
    assert values["u_s"] == pytest.approx(10.0)
    assert values["speed_abs"] == pytest.approx(3000.0)
    assert values["speed_sq"] == pytest.approx(9.0)
    # 100 Н*м при 3000 об/мин это 31,4 кВт; знак показывает направление потока мощности.
    assert values["mech_power_kw"] == pytest.approx(-100 * 3000 * math.pi / 30000)


def test_ewma_alpha_depends_on_time_not_on_rate():
    # Два шага по полсекунды дают то же сглаживание, что один шаг в секунду.
    half = float(ewma_alpha(0.5, 60.0))
    full = float(ewma_alpha(1.0, 60.0))

    assert 1 - (1 - half) ** 2 == pytest.approx(full)


def test_ewma_batch_constant_signal_stays_constant():
    values = np.full((50, 2), 7.0)
    t_s = np.arange(50) * 0.5

    out = ewma_batch(values, t_s, (10.0, 100.0))

    assert out.shape == (50, 2, 2)
    np.testing.assert_allclose(out, 7.0)


def test_ewma_batch_step_response_reaches_63_percent_at_tau():
    # Реакция на ступеньку: через время, равное постоянной времени, выход
    # проходит 63 % пути. Это определение постоянной времени.
    tau = 20.0
    values = np.ones((201, 1))
    values[0, 0] = 0.0
    t_s = np.arange(201) * 0.5

    out = ewma_batch(values, t_s, (tau,))

    index_at_tau = int(tau / 0.5)
    assert out[index_at_tau, 0, 0] == pytest.approx(1 - math.exp(-1), abs=1e-9)


def test_ewma_batch_empty_input():
    out = ewma_batch(np.empty((0, 3)), np.empty(0), (10.0,))

    assert out.shape == (0, 3, 1)


def test_build_features_columns(session):
    features = build_features(session)

    expected = ["row_id", "profile_id", "step", "t_s"] + feature_names() + list(TARGET_COLUMNS)
    assert list(features.columns) == expected
    assert len(features) == len(session)
    assert not features.isna().any().any()


def test_build_features_first_row_equals_instant_values(session):
    features = build_features(session)

    first = features.iloc[0]
    for signal in EWMA_SIGNALS:
        for tau in TIME_CONSTANTS_S:
            assert first[ewma_name(signal, tau)] == pytest.approx(first[signal])


def test_stream_matches_batch(session):
    """Потоковый расчет дает те же признаки, что пакетный."""
    batch = build_features(session)
    state = FeatureState()

    rows = []
    for _, row in session.iterrows():
        sample = {name: row[name] for name in RAW_SIGNALS}
        rows.append(state.update(sample, row["t_s"]))
    stream = pd.DataFrame(rows)

    np.testing.assert_allclose(
        stream[feature_names()].to_numpy(), batch[feature_names()].to_numpy(), rtol=1e-9
    )


def test_stream_matches_batch_with_time_gap(session):
    """Разрыв во времени обрабатывается одинаково в обоих вариантах."""
    with_gap = session.drop(index=range(100, 180)).reset_index(drop=True)
    batch = build_features(with_gap)
    state = FeatureState()

    last = None
    for _, row in with_gap.iterrows():
        last = state.update({name: row[name] for name in RAW_SIGNALS}, row["t_s"])

    for name in feature_names():
        assert last[name] == pytest.approx(batch[name].iloc[-1], rel=1e-9)


def test_stream_accepts_ready_magnitudes():
    """На вход можно подать готовые модули тока и напряжения без осей d и q."""
    sample = {
        "ambient": 25.0,
        "coolant": 40.0,
        "torque": 50.0,
        "speed_abs": 2000.0,
        "i_s": 80.0,
        "u_s": 60.0,
        "i_s_sq": 6400.0,
        "speed_sq": 4.0,
        "mech_power_kw": 10.5,
    }

    features = FeatureState().update(sample, 0.0)

    assert set(features) == set(feature_names())
    assert features["i_s_ewma_60s"] == pytest.approx(80.0)


def test_state_roundtrip(session):
    """Состояние можно сохранить и восстановить без потери точности."""
    state = FeatureState()
    rows = [{name: row[name] for name in RAW_SIGNALS} for _, row in session.iterrows()]
    for i, sample in enumerate(rows[:200]):
        state.update(sample, i * SAMPLE_PERIOD_S)

    restored = FeatureState.from_dict(state.to_dict())
    expected = state.update(rows[200], 200 * SAMPLE_PERIOD_S)
    actual = restored.update(rows[200], 200 * SAMPLE_PERIOD_S)

    assert actual == pytest.approx(expected)


def test_state_roundtrip_before_first_sample():
    restored = FeatureState.from_dict(FeatureState().to_dict())

    assert restored.to_dict()["ewma"] is None


def test_features_ddl_lists_all_columns():
    ddl = features_ddl()

    for name in feature_names() + list(TARGET_COLUMNS):
        assert f"    {name} DOUBLE PRECISION NOT NULL," in ddl


def test_features_sql_file_is_up_to_date():
    """Файл sql/features_layer.sql соответствует списку признаков в коде."""
    path = PROJECT_ROOT / "sql" / "features_layer.sql"

    assert path.read_text(encoding="utf-8") == features_ddl()
