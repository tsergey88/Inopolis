"""Тесты проверки датчиков: внесение неисправностей, сглаживание, порог, обнаружение."""

import numpy as np
import pandas as pd
import pytest

from src.models.sensor_check import (
    SensorCheck,
    calibrate_threshold,
    detect,
    evaluate_detection,
    inject_fault,
    smooth_residual,
    window_peaks,
)

# Десять минут показаний исправного датчика с шагом 0,5 с.
TIME_S = np.arange(0, 600, 0.5)
TRUE_C = 60.0 + 10.0 * np.sin(TIME_S / 120.0)


def test_inject_offset():
    faulty = inject_fault(TRUE_C, TIME_S, "offset", start_s=300.0, magnitude=15.0)

    np.testing.assert_allclose(faulty[TIME_S < 300], TRUE_C[TIME_S < 300])
    np.testing.assert_allclose(faulty[TIME_S >= 300], TRUE_C[TIME_S >= 300] + 15.0)


def test_inject_stuck():
    faulty = inject_fault(TRUE_C, TIME_S, "stuck", start_s=300.0)

    assert np.ptp(faulty[TIME_S >= 300]) == 0.0
    assert faulty[-1] == TRUE_C[TIME_S >= 300][0]


def test_inject_drift():
    faulty = inject_fault(TRUE_C, TIME_S, "drift", start_s=300.0, magnitude=2.0)

    # Через две минуты после начала дрейфа показание ушло на 4 градуса.
    assert (faulty - TRUE_C)[TIME_S == 420.0][0] == pytest.approx(4.0)
    assert (faulty - TRUE_C)[TIME_S == 300.0][0] == pytest.approx(0.0)


def test_inject_does_not_modify_input_and_rejects_unknown_kind():
    original = TRUE_C.copy()
    inject_fault(TRUE_C, TIME_S, "offset", 0.0, 5.0)

    np.testing.assert_array_equal(TRUE_C, original)
    with pytest.raises(ValueError, match="Неизвестный вид"):
        inject_fault(TRUE_C, TIME_S, "noise", 0.0)


def test_inject_after_end_changes_nothing():
    np.testing.assert_array_equal(inject_fault(TRUE_C, TIME_S, "offset", 10_000.0, 5.0), TRUE_C)


def test_detect_finds_offset_and_ignores_short_spike():
    predicted = TRUE_C
    with_offset = inject_fault(TRUE_C, TIME_S, "offset", 300.0, 15.0)
    with_spike = TRUE_C.copy()
    with_spike[400] += 15.0

    alarm_offset = detect(with_offset, predicted, TIME_S, threshold=5.0)
    alarm_spike = detect(with_spike, predicted, TIME_S, threshold=5.0)

    assert not alarm_offset[TIME_S < 300].any()
    assert alarm_offset[TIME_S > 330].all()
    assert not alarm_spike.any()


def test_smooth_residual_follows_constant():
    np.testing.assert_allclose(smooth_residual(np.full(50, 3.0), np.arange(50.0)), 3.0)


def test_window_peaks_and_threshold():
    rng = np.random.default_rng(0)
    measured = TRUE_C + rng.normal(0.0, 0.5, len(TIME_S))

    peaks = window_peaks(measured, TRUE_C, TIME_S, window_s=100.0)
    threshold = calibrate_threshold(peaks, false_alarm_rate=0.2)

    assert len(peaks) == 6
    assert (peaks > threshold).sum() == 1


def test_window_peaks_drops_incomplete_last_window():
    t_s = np.arange(0, 650, 0.5)
    values = np.zeros(len(t_s))

    # 650 секунд это шесть полных окон по 100 секунд и неполное седьмое.
    assert len(window_peaks(values, values, t_s, window_s=100.0)) == 6


def test_stream_check_matches_batch():
    measured = inject_fault(TRUE_C, TIME_S, "offset", 300.0, 15.0)
    batch = detect(measured, TRUE_C, TIME_S, threshold=5.0)
    check = SensorCheck(threshold=5.0)

    stream = [check.update(m, p, t)["alarm"] for m, p, t in zip(measured, TRUE_C, TIME_S)]

    assert stream == list(batch)


def test_evaluate_detection_counts_windows_and_faults():
    t_s = np.arange(0, 1800, 0.5)
    true = 60.0 + 10.0 * np.sin(t_s / 300.0)
    measured = true + np.random.default_rng(1).normal(0.0, 0.3, len(t_s))

    records = pd.DataFrame(
        evaluate_detection(
            measured,
            true,
            t_s,
            threshold=3.0,
            faults=[("offset", 15.0), ("offset", 1.0), ("drift", 5.0)],
            window_s=600.0,
            lead_s=60.0,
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
            measured,
            measured,
            t_s,
            threshold=0.0,
            faults=[("offset", 15.0), ("offset", 200.0), ("stuck", 0.0)],
            window_s=600.0,
            lead_s=60.0,
            range_limits=(-50.0, 250.0),
        )
    )

    assert len(records) == 8
    assert not records[records["kind"] == "clean"]["alarm"].any()
    by_size = records[records["kind"] == "offset"].groupby("magnitude")["alarm"].mean()
    assert by_size[15.0] == 0.0
    assert by_size[200.0] == 1.0
    assert not records[records["kind"] == "stuck"]["alarm"].any()


def test_sensor_check_roundtrip():
    check = SensorCheck(threshold=2.0, tau_s=30.0)
    check.update(50.0, 49.0, 0.0)

    restored = SensorCheck.from_dict(check.to_dict())

    assert restored.update(51.0, 49.0, 1.0) == check.update(51.0, 49.0, 1.0)
