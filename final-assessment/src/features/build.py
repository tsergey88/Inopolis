"""Расчет признаков для модели.

Один и тот же код используется в трех местах: при подготовке обучающей
выборки, в потоковой обработке и в API. Это исключает расхождение признаков
между обучением и работой модели.

Признаки двух видов:
1. Мгновенные значения сигналов и вычисляемых физических величин.
2. Экспоненциальные скользящие средние с несколькими постоянными времени.
   Они описывают тепловую инерцию: температура зависит от того, что двигатель
   делал последние минуты, а не от мгновенного режима.

Сглаживание задано через постоянную времени в секундах, а не через число
отсчетов, поэтому расчет не зависит от частоты прихода данных.

Составляющие тока и напряжения по осям d и q в признаки не входят: в шине CAN
автомобиля они обычно недоступны. Используются только модули тока и напряжения.

Запуск как скрипта печатает SQL-описание слоя признаков:
    python -m src.features.build > sql/features_layer.sql
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from src.config import STATOR_TARGETS, TARGET_ROTOR

# Вычисляемые физические величины (совпадают со слоем enriched).
DERIVED_SIGNALS: tuple[str, ...] = (
    "i_s",
    "u_s",
    "i_s_sq",
    "speed_abs",
    "speed_sq",
    "mech_power_kw",
)

# Мгновенные признаки.
INSTANT_FEATURES: tuple[str, ...] = (
    "ambient",
    "coolant",
    "torque",
    "speed_abs",
    "i_s",
    "u_s",
    "i_s_sq",
    "speed_sq",
    "mech_power_kw",
)

# Сигналы, для которых считаются скользящие средние.
EWMA_SIGNALS: tuple[str, ...] = (
    "ambient",
    "coolant",
    "speed_abs",
    "i_s",
    "u_s",
    "i_s_sq",
    "speed_sq",
    "mech_power_kw",
)

# Постоянные времени сглаживания, секунды: от минуты до сорока минут.
TIME_CONSTANTS_S: tuple[float, ...] = (60.0, 300.0, 1200.0, 2400.0)

KEY_COLUMNS: tuple[str, ...] = ("row_id", "profile_id", "step", "t_s")
TARGET_COLUMNS: tuple[str, ...] = (TARGET_ROTOR,) + STATOR_TARGETS


def ewma_name(signal: str, tau_s: float) -> str:
    """Имя признака со сглаживанием, например i_s_ewma_300s."""
    return f"{signal}_ewma_{int(tau_s)}s"


def feature_names(time_constants: Sequence[float] = TIME_CONSTANTS_S) -> list[str]:
    """Полный список признаков в фиксированном порядке."""
    smoothed = [ewma_name(s, tau) for s in EWMA_SIGNALS for tau in time_constants]
    return list(INSTANT_FEATURES) + smoothed


def derived_signals(signals: Mapping[str, Any]) -> dict[str, Any]:
    """Считает физические величины из исходных сигналов.

    Работает и с отдельными числами, и со столбцами таблицы.
    """
    i_s_sq = signals["i_d"] ** 2 + signals["i_q"] ** 2
    u_s_sq = signals["u_d"] ** 2 + signals["u_q"] ** 2
    speed = signals["motor_speed"]
    return {
        "i_s": np.sqrt(i_s_sq),
        "u_s": np.sqrt(u_s_sq),
        "i_s_sq": i_s_sq,
        "speed_abs": np.abs(speed),
        "speed_sq": (speed / 1000.0) ** 2,
        # момент [Н*м] * угловая скорость [рад/с] / 1000
        "mech_power_kw": signals["torque"] * speed * math.pi / 30000.0,
    }


def derived_from_magnitudes(signals: Mapping[str, Any]) -> dict[str, Any]:
    """Считает те же физические величины из модулей тока и напряжения.

    Так данные приходят от автомобиля: составляющих по осям d и q в шине CAN
    нет, есть только модуль тока i_s и модуль напряжения u_s.
    """
    speed = signals["motor_speed"]
    return {
        "i_s": signals["i_s"],
        "u_s": signals["u_s"],
        "i_s_sq": signals["i_s"] ** 2,
        "speed_abs": np.abs(speed),
        "speed_sq": (speed / 1000.0) ** 2,
        "mech_power_kw": signals["torque"] * speed * math.pi / 30000.0,
    }


def ewma_alpha(dt_s: Any, tau_s: Any) -> Any:
    """Коэффициент сглаживания для шага dt_s при постоянной времени tau_s."""
    return 1.0 - np.exp(-np.asarray(dt_s, dtype=float) / np.asarray(tau_s, dtype=float))


def ewma_batch(
    values: np.ndarray, t_s: np.ndarray, time_constants: Sequence[float]
) -> np.ndarray:
    """Скользящие средние для целой сессии.

    values: массив (число отсчетов, число сигналов)
    t_s: время каждого отсчета в секундах
    Возвращает массив (число отсчетов, число сигналов, число постоянных времени).
    Начальное состояние равно первому значению сигнала.
    """
    n_rows, n_signals = values.shape
    taus = np.asarray(time_constants, dtype=float)
    out = np.empty((n_rows, n_signals, len(taus)), dtype=float)
    if n_rows == 0:
        return out

    dt = np.diff(t_s)
    alphas = ewma_alpha(dt[:, None], taus[None, :])  # (число отсчетов - 1, число постоянных)
    state = np.repeat(values[0][:, None], len(taus), axis=1)
    out[0] = state
    for i in range(1, n_rows):
        state = state + alphas[i - 1] * (values[i][:, None] - state)
        out[i] = state
    return out


def build_features(
    df: pd.DataFrame, time_constants: Sequence[float] = TIME_CONSTANTS_S
) -> pd.DataFrame:
    """Строит таблицу признаков для одной сессии.

    На входе строки слоя enriched или cleaned одной сессии. Если вычисляемых
    величин в таблице нет, они считаются здесь.
    """
    df = df.sort_values("step", kind="stable").reset_index(drop=True)
    if not set(DERIVED_SIGNALS).issubset(df.columns):
        df = df.assign(**derived_signals(df))

    result = df[[c for c in KEY_COLUMNS if c in df.columns]].copy()
    for name in INSTANT_FEATURES:
        result[name] = df[name].astype(float)

    smoothed = ewma_batch(
        df[list(EWMA_SIGNALS)].to_numpy(dtype=float),
        df["t_s"].to_numpy(dtype=float),
        time_constants,
    )
    for i, signal in enumerate(EWMA_SIGNALS):
        for j, tau in enumerate(time_constants):
            result[ewma_name(signal, tau)] = smoothed[:, i, j]

    for name in TARGET_COLUMNS:
        if name in df.columns:
            result[name] = df[name].astype(float)
    return result


class FeatureState:
    """Потоковый расчет признаков: по одному отсчету за раз.

    Хранит по одному числу на каждую пару (сигнал, постоянная времени).
    Состояние сохраняется в словарь и восстанавливается из него, поэтому его
    можно держать во внешнем хранилище между сообщениями.
    """

    def __init__(self, time_constants: Sequence[float] = TIME_CONSTANTS_S) -> None:
        self.time_constants = tuple(float(tau) for tau in time_constants)
        self._ewma: dict[str, float] | None = None
        self._last_t: float | None = None

    def update(self, sample: Mapping[str, float], t_s: float) -> dict[str, float]:
        """Принимает новый отсчет и возвращает признаки для него.

        sample содержит одно из трех:
        - исходные сигналы датасета с составляющими по осям d и q;
        - сигналы автомобиля: обороты, момент, модули тока и напряжения;
        - уже готовые вычисляемые величины.
        """
        values = dict(sample)
        if not set(DERIVED_SIGNALS).issubset(values):
            if "i_d" in values:
                values.update(derived_signals(values))
            else:
                values.update(derived_from_magnitudes(values))

        if self._ewma is None:
            # Первый отсчет: историю не знаем, считаем режим установившимся.
            self._ewma = {
                ewma_name(s, tau): float(values[s])
                for s in EWMA_SIGNALS
                for tau in self.time_constants
            }
        else:
            dt = max(float(t_s) - float(self._last_t), 0.0)
            for tau in self.time_constants:
                alpha = float(ewma_alpha(dt, tau))
                for s in EWMA_SIGNALS:
                    key = ewma_name(s, tau)
                    self._ewma[key] += alpha * (float(values[s]) - self._ewma[key])
        self._last_t = float(t_s)

        features = {name: float(values[name]) for name in INSTANT_FEATURES}
        features.update(self._ewma)
        return features

    def to_dict(self) -> dict[str, Any]:
        """Состояние в виде словаря для сохранения."""
        return {
            "time_constants": list(self.time_constants),
            "last_t": self._last_t,
            "ewma": dict(self._ewma) if self._ewma is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FeatureState":
        """Восстанавливает состояние из словаря."""
        state = cls(data["time_constants"])
        state._last_t = data["last_t"]
        state._ewma = dict(data["ewma"]) if data["ewma"] is not None else None
        return state


def features_ddl(time_constants: Sequence[float] = TIME_CONSTANTS_S) -> str:
    """SQL-описание таблицы слоя признаков, согласованное со списком признаков."""
    lines = [
        "-- Слой features: готовые признаки для обучения моделей.",
        "-- Файл создан командой: python -m src.features.build",
        "-- Вручную не редактировать: список столбцов задается в src/features/build.py.",
        "",
        "CREATE TABLE IF NOT EXISTS features.motor_features (",
        "    row_id      BIGINT PRIMARY KEY,",
        "    profile_id  INTEGER NOT NULL,",
        "    step        INTEGER NOT NULL,",
        "    t_s         DOUBLE PRECISION NOT NULL,",
        "    -- признаки",
    ]
    lines += [f"    {name} DOUBLE PRECISION NOT NULL," for name in feature_names(time_constants)]
    lines.append("    -- целевые переменные")
    lines += [f"    {name} DOUBLE PRECISION NOT NULL," for name in TARGET_COLUMNS]
    lines += [
        "    UNIQUE (profile_id, step)",
        ");",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    print(features_ddl(), end="")
