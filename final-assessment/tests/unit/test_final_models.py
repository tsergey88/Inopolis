"""Тесты обучения, выгрузки, загрузки с проверкой и проверки датчиков."""

import json

import numpy as np
import pandas as pd
import pytest

from src.config import SAMPLE_PERIOD_S, STATOR_TARGETS
from src.data.synthetic import generate_dataset
from src.features.build import build_features
from src.models.runtime import (
    CARD_NAME,
    ModelCheckError,
    OnnxPredictor,
    load_model,
    load_models,
)
from src.models.sensor_check import (
    SensorCheck,
    calibrate_threshold,
    detect,
    evaluate_detection,
    inject_fault,
    smooth_residual,
    window_peaks,
)
from src.models.train import model_specs, runtime_versions, train_all


@pytest.fixture(scope="module")
def features() -> pd.DataFrame:
    raw = generate_dataset(n_sessions=6, n_rows=1500, seed=8)
    raw["row_id"] = np.arange(len(raw))
    raw["step"] = raw.groupby("profile_id").cumcount()
    raw["t_s"] = raw["step"] * SAMPLE_PERIOD_S
    return pd.concat(
        [build_features(part) for _, part in raw.groupby("profile_id")], ignore_index=True
    )


@pytest.fixture(scope="module")
def trained(features, tmp_path_factory):
    """Обученные и выгруженные модели на синтетических данных."""
    models_dir = tmp_path_factory.mktemp("models")
    split = {"train": [1, 2, 3, 4], "test": [5, 6]}
    card = train_all(
        features, split, models_dir, thin_every=5, n_splits=2, window_s=120.0,
        n_jobs=1, verbose=False,
    )
    return models_dir, card


def test_model_specs_do_not_leak_target():
    for name, spec in model_specs().items():
        assert spec["target"] not in spec["features"], name


def test_check_models_use_other_stator_sensors():
    specs = model_specs()
    for sensor in STATOR_TARGETS:
        features = specs[f"check_{sensor}"]["features"]
        assert sensor not in features
        assert all(other in features for other in STATOR_TARGETS if other != sensor)


def test_train_all_writes_files(trained):
    models_dir, card = trained

    assert set(card["models"]) == set(model_specs())
    for name in card["models"]:
        assert (models_dir / f"{name}.onnx").exists()
    assert (models_dir / CARD_NAME).exists()
    assert "onnxruntime==" in (models_dir / "runtime.txt").read_text(encoding="utf-8")


def test_card_contents(trained):
    _, card = trained
    rotor = card["models"]["rotor_pm"]

    assert rotor["target"] == "pm"
    assert rotor["params"]["alpha"] > 0
    assert rotor["export_max_difference"] < 1e-6
    assert set(rotor["test_metrics"]) == {"mae", "rmse", "p95", "max", "r2", "bias"}
    assert len(rotor["control_samples"]["inputs"]) == 16
    assert "sensor_check" not in rotor
    assert card["models"]["check_stator_winding"]["sensor_check"]["alarm_threshold_c"] > 0
    assert card["versions"] == runtime_versions()


def test_model_with_memory_beats_baseline(trained):
    _, card = trained

    assert (
        card["models"]["rotor_pm"]["test_metrics"]["mae"]
        < card["models"]["baseline_v0"]["test_metrics"]["mae"]
    )


def test_load_models_passes_checks(trained, features):
    models_dir, card = trained

    models = load_models(models_dir)

    assert set(models) == set(card["models"])
    rotor = models["rotor_pm"]
    test_rows = features[features["profile_id"] == 5]
    prediction = rotor.predict(test_rows[rotor.features])
    assert prediction.shape == (len(test_rows),)
    assert np.isfinite(prediction).all()


def test_predict_one_matches_batch(trained, features):
    models_dir, _ = trained
    rotor = load_model("rotor_pm", models_dir)
    row = features.iloc[100]

    single = rotor.predict_one(row.to_dict())

    assert single == pytest.approx(rotor.predict(row[rotor.features].to_numpy(dtype=float))[0])


def test_predict_rejects_wrong_input(trained):
    models_dir, _ = trained
    rotor = load_model("rotor_pm", models_dir)

    with pytest.raises(ValueError, match="Ожидается признаков"):
        rotor.predict(np.zeros((1, 3)))
    with pytest.raises(ValueError, match="Не хватает признаков"):
        rotor.predict_one({"ambient": 20.0})


def test_load_detects_changed_file(trained, tmp_path):
    models_dir, _ = trained
    broken = tmp_path / "models"
    broken.mkdir()
    for path in models_dir.iterdir():
        (broken / path.name).write_bytes(path.read_bytes())
    with (broken / "rotor_pm.onnx").open("ab") as file:
        file.write(b"\x00")

    with pytest.raises(ModelCheckError, match="контрольная сумма"):
        load_model("rotor_pm", broken)


def test_load_detects_wrong_answers(trained, tmp_path):
    """Если модель отвечает не так, как при обучении, загрузка останавливается."""
    models_dir, _ = trained
    broken = tmp_path / "models"
    broken.mkdir()
    for path in models_dir.iterdir():
        (broken / path.name).write_bytes(path.read_bytes())
    card = json.loads((broken / CARD_NAME).read_text(encoding="utf-8"))
    card["models"]["rotor_pm"]["control_samples"]["outputs"][0] += 1.0
    (broken / CARD_NAME).write_text(json.dumps(card), encoding="utf-8")

    with pytest.raises(ModelCheckError, match="контрольными примерами"):
        load_model("rotor_pm", broken)
    assert isinstance(load_model("rotor_pm", broken, check=False), OnnxPredictor)


def test_load_unknown_model(trained):
    models_dir, _ = trained

    with pytest.raises(KeyError):
        load_model("no_such_model", models_dir)


# Проверка датчиков

T = np.arange(0, 600, 0.5)
TRUE = 60.0 + 10.0 * np.sin(T / 120.0)


def test_inject_offset():
    faulty = inject_fault(TRUE, T, "offset", start_s=300.0, magnitude=15.0)

    np.testing.assert_allclose(faulty[T < 300], TRUE[T < 300])
    np.testing.assert_allclose(faulty[T >= 300], TRUE[T >= 300] + 15.0)


def test_inject_stuck():
    faulty = inject_fault(TRUE, T, "stuck", start_s=300.0)

    assert np.ptp(faulty[T >= 300]) == 0.0
    assert faulty[-1] == TRUE[T >= 300][0]


def test_inject_drift():
    faulty = inject_fault(TRUE, T, "drift", start_s=300.0, magnitude=2.0)

    # Через две минуты после начала дрейфа показание ушло на 4 градуса.
    assert (faulty - TRUE)[T == 420.0][0] == pytest.approx(4.0)
    assert (faulty - TRUE)[T == 300.0][0] == pytest.approx(0.0)


def test_inject_does_not_modify_input_and_rejects_unknown_kind():
    original = TRUE.copy()
    inject_fault(TRUE, T, "offset", 0.0, 5.0)

    np.testing.assert_array_equal(TRUE, original)
    with pytest.raises(ValueError, match="Неизвестный вид"):
        inject_fault(TRUE, T, "noise", 0.0)


def test_inject_after_end_changes_nothing():
    np.testing.assert_array_equal(inject_fault(TRUE, T, "offset", 10_000.0, 5.0), TRUE)


def test_detect_finds_offset_and_ignores_short_spike():
    predicted = TRUE
    with_offset = inject_fault(TRUE, T, "offset", 300.0, 15.0)
    with_spike = TRUE.copy()
    with_spike[400] += 15.0

    alarm_offset = detect(with_offset, predicted, T, threshold=5.0)
    alarm_spike = detect(with_spike, predicted, T, threshold=5.0)

    assert not alarm_offset[T < 300].any()
    assert alarm_offset[T > 330].all()
    assert not alarm_spike.any()


def test_smooth_residual_follows_constant():
    np.testing.assert_allclose(smooth_residual(np.full(50, 3.0), np.arange(50.0)), 3.0)


def test_window_peaks_and_threshold():
    rng = np.random.default_rng(0)
    measured = TRUE + rng.normal(0.0, 0.5, len(T))

    peaks = window_peaks(measured, TRUE, T, window_s=100.0)
    threshold = calibrate_threshold(peaks, false_alarm_rate=0.2)

    assert len(peaks) == 6
    assert (peaks > threshold).sum() == 1


def test_window_peaks_drops_incomplete_last_window():
    t_s = np.arange(0, 650, 0.5)
    values = np.zeros(len(t_s))

    # 650 секунд это шесть полных окон по 100 секунд и неполное седьмое.
    assert len(window_peaks(values, values, t_s, window_s=100.0)) == 6


def test_stream_check_matches_batch():
    measured = inject_fault(TRUE, T, "offset", 300.0, 15.0)
    batch = detect(measured, TRUE, T, threshold=5.0)
    check = SensorCheck(threshold=5.0)

    stream = [check.update(m, p, t)["alarm"] for m, p, t in zip(measured, TRUE, T)]

    assert stream == list(batch)


def test_evaluate_detection_counts_windows_and_faults():
    t_s = np.arange(0, 1800, 0.5)
    true = 60.0 + 10.0 * np.sin(t_s / 300.0)
    measured = true + np.random.default_rng(1).normal(0.0, 0.3, len(t_s))

    records = pd.DataFrame(
        evaluate_detection(
            measured, true, t_s, threshold=3.0,
            faults=[("offset", 15.0), ("offset", 1.0), ("drift", 5.0)],
            window_s=600.0, lead_s=60.0,
        )
    )

    # Три окна по десять минут, в каждом исправный вариант и три неисправности.
    assert len(records) == 12
    clean = records[records["kind"] == "clean"]
    assert not clean["alarm"].any()
    big = records[(records["kind"] == "offset") & (records["magnitude"] == 15.0)]
    assert big["alarm"].all()
    # Смещение на 15 градусов при пороге 3 находится за несколько секунд.
    assert big["delay_s"].max() < 15.0
    small = records[(records["kind"] == "offset") & (records["magnitude"] == 1.0)]
    assert not small["alarm"].any()
    assert small["delay_s"].isna().all()
    drift = records[records["kind"] == "drift"]
    assert drift["alarm"].all()
    # Дрейф 5 градусов в минуту пересекает порог 3 градуса примерно через 36 секунд
    # плюс запаздывание сглаживания.
    assert 30.0 < drift["delay_s"].mean() < 90.0


def test_evaluate_detection_with_range_check():
    """Проверка диапазона находит только выход за границы, а уход внутри диапазона пропускает."""
    t_s = np.arange(0, 1200, 0.5)
    measured = 60.0 + 10.0 * np.sin(t_s / 300.0)

    records = pd.DataFrame(
        evaluate_detection(
            measured, measured, t_s, threshold=0.0,
            faults=[("offset", 15.0), ("offset", 200.0), ("stuck", 0.0)],
            window_s=600.0, lead_s=60.0, range_limits=(-50.0, 250.0),
        )
    )

    assert len(records) == 8
    assert not records[records["kind"] == "clean"]["alarm"].any()
    by_size = records[records["kind"] == "offset"].groupby("magnitude")["alarm"].mean()
    assert by_size[15.0] == 0.0
    assert by_size[200.0] == 1.0
    assert not records[records["kind"] == "stuck"]["alarm"].any()
