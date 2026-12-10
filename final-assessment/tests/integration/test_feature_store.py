"""Интеграционные тесты хранилища признаков на PostgreSQL."""

import numpy as np
import pytest

from src.data.synthetic import generate_dataset
from src.db import connect, read_frame
from src.etl_pipeline import run_pipeline
from src.feature_store import magnets, offline
from src.feature_store.online import OnlineFeatureStore, materialize
from tests.fakes import FakeRedis
from tests.unit.test_feature_store import both_sources

pytestmark = pytest.mark.integration

N_ROWS = 1500


@pytest.fixture(scope="module")
def store(test_database, tmp_path_factory):
    """Слои данных на синтетическом наборе и заполненное хранилище признаков."""
    path = tmp_path_factory.mktemp("fs") / "measures.csv"
    generate_dataset(n_sessions=2, n_rows=N_ROWS, seed=21).to_csv(path, index=False)
    with connect() as conn:
        run_pipeline(conn, path)
        offline.init_store(conn)
        grades = both_sources()
        summary, _ = magnets.consensus(grades)
        magnets.save_to_db(conn, grades, summary)
        written = offline.backfill(conn, step_s=10.0, magnet_series="H")
        yield conn, written


def test_registry_is_filled(store):
    conn, _ = store
    registry = read_frame(conn, "SELECT name, used_by_model FROM feature_store.feature_registry")

    assert set(registry["name"]) == set(offline.FEATURE_NAMES)
    assert registry["used_by_model"].sum() >= 5


def test_backfill_writes_time_grid(store):
    conn, written = store

    # 1500 отсчетов по полсекунды это 750 секунд: на сетке в 10 секунд 75 точек.
    assert written == {1: 75, 2: 75}
    times = read_frame(
        conn,
        "SELECT event_time_s FROM feature_store.thermal_state WHERE entity_id = 'session-1' ORDER BY 1",
    )["event_time_s"]
    assert list(times[:3]) == [0.0, 10.0, 20.0]


def test_backfill_is_repeatable(store):
    conn, written = store

    again = offline.backfill(conn, profiles=[1], step_s=10.0, magnet_series="H")
    total = read_frame(conn, "SELECT count(*) AS n FROM feature_store.thermal_state")["n"].iloc[0]

    assert again == {1: 75}
    assert total == 150


def test_store_features_match_features_layer(store):
    conn, _ = store
    stored = read_frame(
        conn,
        "SELECT * FROM feature_store.thermal_state WHERE entity_id = 'session-2' ORDER BY event_time_s",
    )
    layer = read_frame(
        conn, "SELECT * FROM features.motor_features WHERE profile_id = 2 ORDER BY step"
    )
    grid = layer[layer["step"] % 20 == 0].reset_index(drop=True)

    for name in ("coolant", "i_s_sq_ewma_300s", "speed_sq_ewma_1200s"):
        np.testing.assert_allclose(stored[name], grid[name], rtol=1e-12)


def test_sql_window_features(store):
    """Оконные признаки из SQL совпадают с расчетом в pandas."""
    conn, _ = store
    stored = read_frame(
        conn,
        "SELECT * FROM feature_store.thermal_state WHERE entity_id = 'session-1' ORDER BY event_time_s",
    )
    layer = read_frame(
        conn,
        "SELECT t_s, mech_power_kw, stator_winding FROM features.motor_features WHERE profile_id = 1 ORDER BY step",
    )

    at = 600.0
    window = layer[(layer["t_s"] >= at - 300) & (layer["t_s"] <= at)]
    row = stored[stored["event_time_s"] == at].iloc[0]
    assert row["load_avg_300s"] == pytest.approx(window["mech_power_kw"].mean())

    minute = layer[(layer["t_s"] >= at - 60) & (layer["t_s"] <= at)]
    expected_rate = minute["stator_winding"].iloc[-1] - minute["stator_winding"].iloc[0]
    assert row["winding_rate_c_per_min"] == pytest.approx(expected_rate)
    # В первой точке сессии истории нет: скорость равна нулю, а не пропуску.
    assert stored["winding_rate_c_per_min"].iloc[0] == 0.0


def test_margins_from_insulation_limit_and_magnet_catalogs(store):
    conn, _ = store
    row = read_frame(
        conn,
        "SELECT s.winding_margin_c, s.magnet_margin_c, s.remanence_loss_pct, f.stator_winding, f.pm "
        "FROM feature_store.thermal_state s "
        "JOIN features.motor_features f ON f.profile_id = 1 AND f.t_s = s.event_time_s "
        "WHERE s.entity_id = 'session-1' AND s.event_time_s = 300",
    ).iloc[0]
    series = read_frame(conn, "SELECT * FROM feature_store.magnet_series WHERE series = 'H'").iloc[
        0
    ]

    assert row["winding_margin_c"] == pytest.approx(155.0 - row["stator_winding"])
    assert row["magnet_margin_c"] == pytest.approx(series["tmax_c"] - row["pm"])
    assert row["remanence_loss_pct"] == pytest.approx(
        -series["alpha_br_pct_per_c"] * (row["pm"] - 20)
    )

    try:
        offline.backfill(conn, profiles=[1], insulation_limit=180.0)
        other = read_frame(
            conn,
            "SELECT winding_margin_c, magnet_margin_c FROM feature_store.thermal_state "
            "WHERE entity_id = 'session-1' AND event_time_s = 300",
        ).iloc[0]
        assert other["winding_margin_c"] == pytest.approx(180.0 - row["stator_winding"])
        # Класс магнитов не задан: показатели магнитов остаются пустыми.
        assert other["magnet_margin_c"] is None or np.isnan(other["magnet_margin_c"])
    finally:
        offline.backfill(conn, profiles=[1], magnet_series="H")


def test_unknown_magnet_series_is_an_error(store):
    conn, _ = store

    with pytest.raises(Exception, match="не найден"):
        offline.backfill(conn, profiles=[1], magnet_series="h")
    conn.rollback()


def test_observed_rotor_max_uses_train_sessions(store, tmp_path):
    from src.feature_store import materialize

    conn, _ = store
    sessions = read_frame(
        conn, "SELECT profile_id, pm_max FROM enriched.sessions ORDER BY profile_id"
    )
    split = tmp_path / "split.json"
    split.write_text('{"train": [1], "test": [2]}', encoding="utf-8")

    everything = materialize.observed_rotor_max(conn, tmp_path / "missing.json")
    train_only = materialize.observed_rotor_max(conn, split)

    assert everything == pytest.approx(sessions["pm_max"].max())
    assert train_only == pytest.approx(sessions.loc[sessions["profile_id"] == 1, "pm_max"].iloc[0])


def test_magnet_tables_filled(store):
    conn, _ = store
    grades = read_frame(
        conn, "SELECT source, count(*) AS n FROM feature_store.magnet_grades GROUP BY source"
    )
    series = read_frame(conn, "SELECT series, sources FROM feature_store.magnet_series")

    assert dict(zip(grades["source"], grades["n"])) == {"VAC": 7, "E-Magnets UK": 7}
    # Во фрагменте VAC нет марок класса EH, остальные классы есть в обоих источниках.
    assert dict(zip(series["series"], series["sources"])) == {
        "N": 2,
        "M": 2,
        "H": 2,
        "SH": 2,
        "UH": 2,
        "EH": 1,
        "AH": 2,
    }


def test_point_in_time_lookup(store):
    conn, _ = store

    exact = offline.get_historical_features(conn, "session-1", 300.0, ["coolant"])
    between = offline.get_historical_features(conn, "session-1", 307.5, ["coolant"])
    before_start = offline.get_historical_features(conn, "session-1", -1.0)
    unknown = offline.get_historical_features(conn, "session-999", 100.0)

    assert exact["event_time_s"] == 300.0
    # Между точками сетки берется последняя запись из прошлого, а не ближайшая.
    assert between == exact
    assert before_start is None and unknown is None


def test_training_frame_defaults_to_model_features(store):
    """По умолчанию в обучающую выборку не попадают признаки, вычисленные из цели."""
    conn, _ = store

    frame = offline.get_training_frame(conn, ["session-1"])

    assert set(frame.columns) == {"entity_id", "event_time_s", *offline.MODEL_FEATURE_NAMES}
    assert "magnet_margin_c" not in frame.columns


def test_training_frame(store):
    conn, _ = store

    frame = offline.get_training_frame(
        conn, ["session-1", "session-2"], ["coolant", "load_avg_300s"]
    )

    assert list(frame.columns) == ["entity_id", "event_time_s", "coolant", "load_avg_300s"]
    assert len(frame) == 150
    with pytest.raises(KeyError):
        offline.get_training_frame(conn, ["session-1"], ["pm"])


def test_materialize_online_from_postgres(store):
    conn, _ = store
    client = FakeRedis()

    written = materialize(conn, client)
    online = OnlineFeatureStore(client)
    latest = online.get_features("session-1")
    expected = offline.get_historical_features(conn, "session-1", 1e9)

    assert written == 2
    assert latest["event_time_s"] == 740.0
    assert latest == pytest.approx(expected)
