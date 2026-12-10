"""Тесты модуля экспериментов на небольших синтетических данных."""

import numpy as np
import pandas as pd
import pytest

from src.config import SAMPLE_PERIOD_S
from src.data.synthetic import generate_dataset
from src.features.build import EWMA_SIGNALS, TIME_CONSTANTS_S, build_features, feature_names
from src.models.experiments import (
    MODEL_TITLES,
    PARAM_SPACES,
    add_ewma_columns,
    bootstrap_ci,
    build_model,
    compare_paired,
    holm,
    oof_predictions,
    session_mae,
    thin,
    tune,
)


@pytest.fixture(scope="module")
def features() -> pd.DataFrame:
    """Признаки для шести коротких синтетических сессий."""
    raw = generate_dataset(n_sessions=6, n_rows=400, seed=4)
    raw["row_id"] = np.arange(len(raw))
    raw["step"] = raw.groupby("profile_id").cumcount()
    raw["t_s"] = raw["step"] * SAMPLE_PERIOD_S
    parts = [build_features(part) for _, part in raw.groupby("profile_id")]
    return pd.concat(parts, ignore_index=True)


def test_thin_keeps_every_nth_row(features):
    thinned = thin(features, every=10)

    assert len(thinned) == len(features) // 10
    assert (thinned["step"] % 10 == 0).all()


@pytest.mark.parametrize("name", list(MODEL_TITLES))
def test_build_model_fits_and_predicts(features, name):
    small = thin(features, every=5)
    params = {"n_estimators": 5} if name == "rf" else {}
    params = {"max_iter": 20} if name in ("hgb", "mlp") else params

    model = build_model(name, **params).fit(small[feature_names()], small["pm"])
    prediction = model.predict(small[feature_names()])

    assert prediction.shape == (len(small),)
    assert np.isfinite(prediction).all()


def test_build_model_unknown_name():
    with pytest.raises(ValueError, match="Неизвестная модель"):
        build_model("xgboost")


def test_param_spaces_cover_all_models():
    assert set(PARAM_SPACES) == set(MODEL_TITLES)


def test_tune_returns_best_params_from_space(features):
    small = thin(features, every=5)

    best, table = tune(
        "ridge",
        small[feature_names()],
        small["pm"],
        small["profile_id"],
        n_iter=4,
        n_splits=3,
        n_jobs=1,
    )

    assert best["alpha"] in PARAM_SPACES["ridge"]["alpha"]
    assert len(table) == 4
    assert table["mae"].is_monotonic_increasing
    assert table.loc[0, "alpha"] == best["alpha"]


def test_tune_handles_nested_model_and_tuple_params(features):
    small = thin(features, every=5)
    space = {"hidden_layer_sizes": [(4,), (8, 4)], "alpha": [1e-3]}

    best, table = tune(
        "mlp",
        small[feature_names()],
        small["pm"],
        small["profile_id"],
        n_iter=2,
        n_splits=2,
        n_jobs=1,
        space=space,
    )

    assert best["hidden_layer_sizes"] in space["hidden_layer_sizes"]
    assert len(table) == 2
    build_model("mlp", **best)


def test_oof_predictions_cover_every_row(features):
    small = thin(features, every=5)

    prediction = oof_predictions(
        build_model("ridge", alpha=1.0),
        small[feature_names()],
        small["pm"],
        small["profile_id"],
        n_splits=3,
        n_jobs=1,
    )

    assert prediction.shape == (len(small),)
    assert np.isfinite(prediction).all()


def test_session_mae():
    result = session_mae([1, 1, 2], [10.0, 20.0, 30.0], [12.0, 20.0, 27.0])

    assert result.loc[1] == pytest.approx(1.0)
    assert result.loc[2] == pytest.approx(3.0)


def test_bootstrap_ci_contains_mean_and_is_reproducible():
    values = np.random.default_rng(0).normal(2.0, 1.0, 50)

    low, high = bootstrap_ci(values)

    assert low < values.mean() < high
    assert (low, high) == bootstrap_ci(values)
    assert high - low < 1.0


def test_compare_paired_detects_improvement():
    sessions = pd.Index(range(30), name="profile_id")
    rng = np.random.default_rng(1)
    mae_a = pd.Series(rng.uniform(4.0, 8.0, 30), index=sessions)
    mae_b = mae_a - rng.uniform(0.5, 1.5, 30)

    result = compare_paired(mae_a, mae_b)

    assert result["sessions"] == 30
    assert result["diff"] == pytest.approx((mae_a - mae_b).mean())
    assert result["ci_low"] > 0
    assert result["p_value"] < 0.001
    assert result["b_better_share"] == 1.0


def test_compare_paired_no_difference():
    mae = pd.Series([1.0, 2.0, 3.0])

    result = compare_paired(mae, mae.copy())

    assert result["p_value"] == 1.0
    assert result["diff"] == 0.0


def test_compare_paired_uses_only_common_sessions():
    mae_a = pd.Series([5.0, 6.0, 7.0], index=[1, 2, 3])
    mae_b = pd.Series([4.0, 5.0, 9.0], index=[2, 3, 4])

    assert compare_paired(mae_a, mae_b)["sessions"] == 2


def test_holm_known_values():
    # Пример: три значения, поправка умножает на 3, 2 и 1 по возрастанию.
    adjusted = holm([0.01, 0.04, 0.03])

    assert adjusted == pytest.approx([0.03, 0.06, 0.06])


def test_holm_caps_at_one():
    assert holm([0.6, 0.9]) == pytest.approx([1.0, 1.0])


def test_add_ewma_columns_matches_feature_builder(features):
    """Пересчет скользящих средних дает те же столбцы, что слой признаков."""
    names = [f"{s}_ewma_{int(tau)}s" for s in EWMA_SIGNALS for tau in TIME_CONSTANTS_S]
    stripped = features.drop(columns=names)

    rebuilt = add_ewma_columns(stripped, EWMA_SIGNALS, TIME_CONSTANTS_S)

    np.testing.assert_allclose(rebuilt[names], features[names], rtol=1e-12)
    assert names[0] not in stripped.columns
