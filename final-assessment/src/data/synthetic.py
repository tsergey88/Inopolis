"""Генератор синтетических сессий в формате датасета.

Нужен для тестов, проверки конвейера без реального файла и для демонстрации
(автомобиль sim-synthetic в имитаторе). Для обучения моделей и выводов
в отчете синтетические данные не используются.

Модель упрощенная: обороты и момент меняются ступенями, температуры
следуют за потерями с тепловой инерцией первого порядка.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from src.config import RAW_COLUMNS, SAMPLE_PERIOD_S

# Наибольшие обороты синтетического двигателя, об/мин.
MAX_SPEED_RPM = 6000.0


def _first_order(target: np.ndarray, tau_s: float, start: float) -> np.ndarray:
    """Инерционное звено первого порядка: выход плавно идет к target."""
    alpha = 1.0 - np.exp(-SAMPLE_PERIOD_S / tau_s)
    out = np.empty_like(target)
    value = start
    for i, goal in enumerate(target):
        value += alpha * (goal - value)
        out[i] = value
    return out


def generate_session(profile_id: int, n_rows: int, seed: int = 0) -> pd.DataFrame:
    """Создает одну сессию записи длиной n_rows отсчетов."""
    rng = np.random.default_rng(seed + profile_id)

    # Режим работы меняется ступенями случайной длины.
    speed = np.empty(n_rows)
    torque = np.empty(n_rows)
    i = 0
    while i < n_rows:
        length = int(rng.integers(60, 600))
        speed[i : i + length] = rng.uniform(0.0, MAX_SPEED_RPM)
        torque[i : i + length] = rng.uniform(-150.0, 250.0)
        i += length
    speed = _first_order(speed, 5.0, speed[0])
    torque = _first_order(torque, 2.0, torque[0])

    # Электрические величины: ток по оси q пропорционален моменту,
    # ток по оси d растет по модулю с оборотами (ослабление поля).
    i_q = torque * 1.1
    i_d = -speed / MAX_SPEED_RPM * 120.0
    u_q = speed / MAX_SPEED_RPM * 130.0 + i_q * 0.02
    u_d = -speed / MAX_SPEED_RPM * i_q * 0.4

    ambient = 24.0 + rng.normal(0.0, 0.3, n_rows).cumsum() * 0.01
    coolant = np.full(n_rows, rng.uniform(20.0, 60.0))

    # Потери: в меди пропорциональны квадрату тока, в стали растут с оборотами.
    copper = (i_d**2 + i_q**2) / 1000.0
    iron = (speed / 1000.0) ** 1.5
    stator_winding = _first_order(coolant + 0.9 * copper + 2.0 * iron, 400.0, coolant[0])
    stator_tooth = _first_order(coolant + 0.6 * copper + 2.0 * iron, 700.0, coolant[0])
    stator_yoke = _first_order(coolant + 0.3 * copper + 1.5 * iron, 900.0, coolant[0])
    pm = _first_order(0.6 * stator_tooth + 0.4 * coolant + 4.0 * iron, 1800.0, coolant[0])

    frame = pd.DataFrame(
        {
            "u_q": u_q,
            "coolant": coolant,
            "stator_winding": stator_winding,
            "u_d": u_d,
            "stator_tooth": stator_tooth,
            "motor_speed": speed,
            "i_d": i_d,
            "i_q": i_q,
            "pm": pm,
            "stator_yoke": stator_yoke,
            "ambient": ambient,
            "torque": torque,
        }
    )
    frame += rng.normal(0.0, 0.05, frame.shape)
    frame["profile_id"] = profile_id
    return frame[list(RAW_COLUMNS)]


def generate_dataset(n_sessions: int = 3, n_rows: int = 2000, seed: int = 0) -> pd.DataFrame:
    """Создает несколько сессий подряд, как в исходном файле."""
    sessions = [generate_session(pid, n_rows, seed) for pid in range(1, n_sessions + 1)]
    return pd.concat(sessions, ignore_index=True)


def write_csv(path: Path, n_sessions: int = 3, n_rows: int = 2000, seed: int = 0) -> Path:
    """Сохраняет синтетический набор в CSV с тем же заголовком, что у датасета."""
    generate_dataset(n_sessions, n_rows, seed).to_csv(path, index=False)
    return path
