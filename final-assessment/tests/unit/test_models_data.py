"""Тесты разбиения выборки и метрик."""

import numpy as np
import pandas as pd
import pytest

from src.features.build import feature_names
from src.models.dataset import FEATURE_SETS, apply_split, load_split, make_split, save_split
from src.models.metrics import metrics_by_range, metrics_by_session, regression_metrics


@pytest.fixture
def session_stats() -> pd.DataFrame:
    rng = np.random.default_rng(0)
    return pd.DataFrame({"profile_id": np.arange(1, 61), "pm_max": rng.uniform(40, 115, 60)})


def test_split_has_no_overlap_and_covers_all_sessions(session_stats):
    split = make_split(session_stats)

    assert not set(split["train"]) & set(split["test"])
    assert sorted(split["train"] + split["test"]) == list(range(1, 61))


def test_split_test_fraction(session_stats):
    split = make_split(session_stats, test_fraction=0.2)

    assert len(split["test"]) == 12


def test_split_is_reproducible(session_stats):
    assert make_split(session_stats, seed=7) == make_split(session_stats, seed=7)
    assert make_split(session_stats, seed=7) != make_split(session_stats, seed=8)


def test_split_puts_hot_and_cold_sessions_in_test(session_stats):
    split = make_split(session_stats)
    test_max = session_stats.set_index("profile_id").loc[split["test"], "pm_max"]
    low, high = session_stats["pm_max"].quantile([1 / 3, 2 / 3])

    assert (test_max <= low).any()
    assert (test_max >= high).any()


def test_split_roundtrip(tmp_path, session_stats):
    split = make_split(session_stats)
    path = tmp_path / "nested" / "split.json"

    save_split(split, path)

    assert load_split(path) == split


def test_apply_split_separates_rows():
    data = pd.DataFrame({"profile_id": [1, 1, 2, 3, 3, 3], "x": range(6)})

    train, test = apply_split(data, {"train": [1, 3], "test": [2]})

    assert list(train["x"]) == [0, 1, 3, 4, 5]
    assert list(test["x"]) == [2]


def test_feature_sets_are_nested():
    assert (
        set(FEATURE_SETS["instant"]) < set(FEATURE_SETS["ewma"]) < set(FEATURE_SETS["ewma_stator"])
    )
    assert FEATURE_SETS["ewma"] == feature_names()
    # Целевая переменная в признаки не попадает.
    assert all("pm" != name for names in FEATURE_SETS.values() for name in names)


def test_regression_metrics_known_values():
    metrics = regression_metrics([10.0, 20.0, 30.0, 40.0], [12.0, 20.0, 27.0, 41.0])

    assert metrics["mae"] == pytest.approx(1.5)
    assert metrics["rmse"] == pytest.approx(np.sqrt((4 + 0 + 9 + 1) / 4))
    assert metrics["max"] == pytest.approx(3.0)
    assert metrics["bias"] == pytest.approx(0.0)
    assert metrics["r2"] == pytest.approx(1 - 14 / 500)


def test_regression_metrics_perfect_prediction():
    metrics = regression_metrics([1.0, 2.0, 3.0], [1.0, 2.0, 3.0])

    assert metrics["mae"] == 0.0
    assert metrics["r2"] == pytest.approx(1.0)


def test_regression_metrics_constant_target():
    assert np.isnan(regression_metrics([5.0, 5.0], [5.0, 6.0])["r2"])


def test_metrics_by_session():
    table = metrics_by_session([1, 1, 2, 2], [10.0, 20.0, 30.0, 40.0], [11.0, 21.0, 30.0, 44.0])

    assert list(table.index) == [1, 2]
    assert table.loc[1, "mae"] == pytest.approx(1.0)
    assert table.loc[2, "mae"] == pytest.approx(2.0)
    assert table.loc[2, "rows"] == 2


def test_metrics_by_range():
    table = metrics_by_range([25.0, 35.0, 85.0], [26.0, 33.0, 95.0], edges=[20, 40, 60, 100])

    assert list(table["rows"]) == [2, 1]
    assert table["mae"].iloc[0] == pytest.approx(1.5)
    assert table["bias"].iloc[1] == pytest.approx(10.0)
