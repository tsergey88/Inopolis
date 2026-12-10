"""Проверка правдоподобия датчика температуры по расхождению с прогнозом модели.

Идея: модель предсказывает, что должен показывать датчик. Если показание
устойчиво отличается от прогноза больше чем на порог, датчик считается
подозрительным. Расхождение сглаживается, чтобы короткие броски не вызывали
ложных срабатываний.

Здесь же лежит внесение искусственных неисправностей: настоящих отказов
в датасете нет, поэтому качество проверки оценивается на внесенных.
"""

from __future__ import annotations

from typing import Iterator, Sequence

import numpy as np

from src.features.build import ewma_alpha, ewma_batch

FAULT_KINDS: tuple[str, ...] = ("offset", "stuck", "drift")
FAULT_TITLES = {
    "offset": "смещение",
    "stuck": "залипание",
    "drift": "дрейф",
}

# Постоянная времени сглаживания расхождения, секунды.
RESIDUAL_TAU_S = 30.0
# Длина окна, по которому оценивается доля ложных срабатываний, секунды.
CHECK_WINDOW_S = 600.0
# Допустимая доля окон с ложным срабатыванием на исправном датчике.
FALSE_ALARM_RATE = 0.05
# Окно, покрытое данными меньше чем на эту долю длины (обычно последнее
# в сессии), в оценку не берется: в нем меньше возможностей для срабатывания.
MIN_WINDOW_COVERAGE = 0.9


def inject_fault(
    values: Sequence[float],
    t_s: Sequence[float],
    kind: str,
    start_s: float,
    magnitude: float = 0.0,
) -> np.ndarray:
    """Возвращает показания датчика с неисправностью, начиная с момента start_s.

    offset - к показанию прибавляется magnitude градусов
    stuck  - показание замирает на значении в момент start_s
    drift  - показание уходит со скоростью magnitude градусов в минуту
    """
    values = np.asarray(values, dtype=float)
    t_s = np.asarray(t_s, dtype=float)
    faulty = values.copy()
    active = t_s >= start_s
    if not active.any():
        return faulty

    if kind == "offset":
        faulty[active] += magnitude
    elif kind == "stuck":
        faulty[active] = values[active][0]
    elif kind == "drift":
        faulty[active] += magnitude * (t_s[active] - start_s) / 60.0
    else:
        raise ValueError(f"Неизвестный вид неисправности: {kind}")
    return faulty


def smooth_residual(
    residual: Sequence[float], t_s: Sequence[float], tau_s: float = RESIDUAL_TAU_S
) -> np.ndarray:
    """Сглаженное расхождение между показанием и прогнозом."""
    residual = np.asarray(residual, dtype=float).reshape(-1, 1)
    return ewma_batch(residual, np.asarray(t_s, dtype=float), (tau_s,))[:, 0, 0]


def _full_windows(t_s: np.ndarray, window_s: float) -> Iterator[tuple[int, np.ndarray]]:
    """Окна длиной window_s от начала сессии: номер окна и маска его отсчетов."""
    index = np.floor((t_s - t_s[0]) / window_s).astype(int)
    for window in np.unique(index):
        mask = index == window
        if t_s[mask][-1] - t_s[mask][0] >= MIN_WINDOW_COVERAGE * window_s:
            yield int(window), mask


def detect(
    measured: Sequence[float],
    predicted: Sequence[float],
    t_s: Sequence[float],
    threshold: float,
    tau_s: float = RESIDUAL_TAU_S,
) -> np.ndarray:
    """Признак неисправности для каждого отсчета одной сессии."""
    residual = np.asarray(measured, dtype=float) - np.asarray(predicted, dtype=float)
    return np.abs(smooth_residual(residual, t_s, tau_s)) > threshold


def window_peaks(
    measured: Sequence[float],
    predicted: Sequence[float],
    t_s: Sequence[float],
    window_s: float,
    tau_s: float = RESIDUAL_TAU_S,
) -> np.ndarray:
    """Наибольшее сглаженное расхождение в каждом окне длиной window_s.

    Сглаживание в каждом окне начинается заново, как при новом подключении
    диагностического оборудования. Неполное окно в конце сессии отбрасывается.
    """
    residual = np.asarray(measured, dtype=float) - np.asarray(predicted, dtype=float)
    t_s = np.asarray(t_s, dtype=float)
    peaks = []
    for _, mask in _full_windows(t_s, window_s):
        smoothed = smooth_residual(residual[mask], t_s[mask], tau_s)
        peaks.append(float(np.abs(smoothed).max()))
    return np.asarray(peaks)


def calibrate_threshold(
    clean_peaks: Sequence[float], false_alarm_rate: float = FALSE_ALARM_RATE
) -> float:
    """Порог, при котором на исправном датчике срабатывает заданная доля окон."""
    return float(np.quantile(np.asarray(clean_peaks, dtype=float), 1.0 - false_alarm_rate))


class SensorCheck:
    """Потоковая проверка одного датчика: по одному отсчету за раз."""

    def __init__(self, threshold: float, tau_s: float = RESIDUAL_TAU_S) -> None:
        self.threshold = float(threshold)
        self.tau_s = float(tau_s)
        self._smoothed: float | None = None
        self._last_t: float | None = None

    def update(self, measured: float, predicted: float, t_s: float) -> dict[str, float | bool]:
        """Принимает показание и прогноз, возвращает расхождение и признак неисправности."""
        residual = float(measured) - float(predicted)
        if self._smoothed is None:
            self._smoothed = residual
        else:
            dt = max(float(t_s) - float(self._last_t), 0.0)
            self._smoothed += float(ewma_alpha(dt, self.tau_s)) * (residual - self._smoothed)
        self._last_t = float(t_s)
        return {
            "residual": residual,
            "smoothed": self._smoothed,
            "alarm": abs(self._smoothed) > self.threshold,
        }

    def to_dict(self) -> dict[str, float | None]:
        """Состояние в виде словаря для сохранения."""
        return {
            "threshold": self.threshold,
            "tau_s": self.tau_s,
            "smoothed": self._smoothed,
            "last_t": self._last_t,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "SensorCheck":
        """Восстанавливает состояние из словаря."""
        check = cls(data["threshold"], data["tau_s"])
        check._smoothed = data["smoothed"]
        check._last_t = data["last_t"]
        return check


def evaluate_detection(
    measured: Sequence[float],
    predicted: Sequence[float],
    t_s: Sequence[float],
    threshold: float,
    faults: Sequence[tuple[str, float]],
    window_s: float = CHECK_WINDOW_S,
    lead_s: float = 60.0,
    tau_s: float = RESIDUAL_TAU_S,
    range_limits: tuple[float, float] | None = None,
) -> list[dict]:
    """Проверяет обнаружение неисправностей на одной сессии.

    Сессия режется на окна длиной window_s. Каждое окно проверяется сначала
    как есть (исправный датчик), затем с каждой неисправностью из списка
    faults, внесенной через lead_s секунд после начала окна.

    faults: пары (вид неисправности, величина).
    range_limits: если заданы границы (нижняя, верхняя), вместо сравнения
    с прогнозом применяется проверка диапазона, как в блоке управления:
    срабатывание, когда показание выходит за границы. predicted и threshold
    при этом не используются. Так считается базовый вариант для сравнения.
    Возвращает по одной записи на окно и вариант: вид "clean" для исправного
    датчика, признак срабатывания и задержку обнаружения в секундах.
    """
    measured = np.asarray(measured, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    t_s = np.asarray(t_s, dtype=float)

    def alarms(values: np.ndarray, time: np.ndarray, mask: np.ndarray) -> np.ndarray:
        if range_limits is not None:
            low, high = range_limits
            return (values < low) | (values > high)
        return detect(values, predicted[mask], time, threshold, tau_s)

    records: list[dict] = []
    for window, mask in _full_windows(t_s, window_s):
        time = t_s[mask]
        clean = alarms(measured[mask], time, mask)
        records.append(
            {
                "window": window,
                "kind": "clean",
                "magnitude": 0.0,
                "alarm": bool(clean.any()),
                "delay_s": np.nan,
            }
        )
        start = time[0] + lead_s
        for kind, magnitude in faults:
            faulty = inject_fault(measured[mask], time, kind, start, magnitude)
            alarm = alarms(faulty, time, mask) & (time >= start)
            delay = float(time[alarm][0] - start) if alarm.any() else np.nan
            records.append(
                {
                    "window": window,
                    "kind": kind,
                    "magnitude": float(magnitude),
                    "alarm": bool(alarm.any()),
                    "delay_s": delay,
                }
            )
    return records
