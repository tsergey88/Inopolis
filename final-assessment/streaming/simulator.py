"""Имитатор автомобиля: превращает записанную сессию в поток сообщений.

Сообщение содержит только те сигналы, которые есть в шине CAN автомобиля:
вместо составляющих тока и напряжения по осям d и q передаются их модули.
Измеренная температура ротора передается отдельным полем reference_pm:
в автомобиле ее нет, но на стенде она известна и позволяет показывать
ошибку оценки в реальном времени.

Имитатор умеет вносить неисправность датчика статора: смещение, залипание
или дрейф показаний с заданного момента.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import pandas as pd
import psycopg

from src.config import PROJECT_ROOT, SAMPLE_PERIOD_S, STATOR_TARGETS
from src.data.synthetic import generate_session
from src.db import read_frame
from src.models.dataset import SPLIT_PATH, load_split
from src.models.sensor_check import FAULT_KINDS, inject_fault

SAMPLE_PATH = PROJECT_ROOT / "data" / "samples" / "session_sample.csv"
# Сессия, из которой взят файл-пример: первые 40 минут. Она тестовая, модель
# на ней не обучалась. Выбрана намеренно не лучшая запись: ошибка оценки
# на этом отрезке 4,6 °C при средней по тестовым сессиям 3,8 °C.
SAMPLE_SESSION = 26

ROLE_NOTES = {
    "test": "Тестовая сессия: модель на ней не обучалась.",
    "train": "Обучающая сессия: модель ее видела, ошибка на экране занижена.",
    "synthetic": (
        "Это не настоящий двигатель: модель на таких данных не обучалась, "
        "оценка ротора и проверка датчиков здесь ненадежны."
    ),
}

# Названия датчиков в родительном падеже: для текста описания сессии.
SENSOR_NAMES = {
    "stator_winding": "обмотки статора",
    "stator_tooth": "зубца статора",
    "stator_yoke": "ярма статора",
}

SIGNAL_COLUMNS: tuple[str, ...] = (
    "t_s",
    "ambient",
    "coolant",
    "motor_speed",
    "torque",
    "i_s",
    "u_s",
    "stator_winding",
    "stator_tooth",
    "stator_yoke",
    "reference_pm",
)


@dataclass(frozen=True)
class Fault:
    """Неисправность датчика статора, которую вносит имитатор."""

    sensor: str
    kind: str
    start_s: float
    magnitude: float = 0.0

    def __post_init__(self) -> None:
        if self.sensor not in STATOR_TARGETS:
            raise ValueError(f"Неизвестный датчик: {self.sensor}")
        if self.kind not in FAULT_KINDS:
            raise ValueError(f"Неизвестный вид неисправности: {self.kind}")


def load_session(conn: psycopg.Connection, profile_id: int) -> pd.DataFrame:
    """Читает сессию из слоя enriched в формате сообщений автомобиля."""
    frame = read_frame(
        conn,
        "SELECT t_s, ambient, coolant, motor_speed, torque, i_s, u_s, "
        "stator_winding, stator_tooth, stator_yoke, pm AS reference_pm "
        "FROM enriched.measurements WHERE profile_id = %s ORDER BY step",
        (profile_id,),
    )
    if frame.empty:
        raise ValueError(f"Сессия {profile_id} не найдена в слое enriched")
    return frame


def load_sample(path: Path = SAMPLE_PATH) -> pd.DataFrame:
    """Читает пример сессии из файла: для тестов и запуска без базы данных."""
    return pd.read_csv(path)


def load_synthetic(n_rows: int = 4800, seed: int = 7) -> pd.DataFrame:
    """Синтетическая сессия в формате сообщений автомобиля.

    Данные создает упрощенная тепловая модель из src/data/synthetic.py.
    Это заведомо другой "двигатель": на нем видно, как система ведет себя
    на данных, непохожих на обучающие.
    """
    raw = generate_session(profile_id=1, n_rows=n_rows, seed=seed)
    return pd.DataFrame(
        {
            "t_s": np.arange(len(raw)) * SAMPLE_PERIOD_S,
            "ambient": raw["ambient"],
            "coolant": raw["coolant"],
            "motor_speed": raw["motor_speed"],
            "torque": raw["torque"],
            "i_s": np.hypot(raw["i_d"], raw["i_q"]),
            "u_s": np.hypot(raw["u_d"], raw["u_q"]),
            "stator_winding": raw["stator_winding"],
            "stator_tooth": raw["stator_tooth"],
            "stator_yoke": raw["stator_yoke"],
            "reference_pm": raw["pm"],
        }
    )


def session_role(profile_id: int, split_path: Path = SPLIT_PATH) -> str | None:
    """Говорит, тестовая это сессия или обучающая, по сохраненному разбиению."""
    if not split_path.exists():
        return None
    split = load_split(split_path)
    if profile_id in split["test"]:
        return "test"
    if profile_id in split["train"]:
        return "train"
    return None


def apply_fault(frame: pd.DataFrame, fault: Fault | None) -> pd.DataFrame:
    """Возвращает сессию с внесенной неисправностью датчика."""
    if fault is None:
        return frame
    result = frame.copy()
    result[fault.sensor] = inject_fault(
        frame[fault.sensor], frame["t_s"], fault.kind, fault.start_s, fault.magnitude
    )
    return result


def describe(
    source: str,
    n_rows: int,
    speed: float,
    fault: Fault | None = None,
    role: str | None = None,
) -> str:
    """Описание сессии имитатора для показа в интерфейсе.

    role: "test", "train" или "synthetic". От него зависит пометка о том,
    можно ли доверять ошибке, которая видна на экране.
    """
    minutes = n_rows * SAMPLE_PERIOD_S / 60
    if speed <= 0:
        pace = "без пауз"
    elif speed == 1:
        pace = "в реальном времени"
    else:
        pace = f"ускорение в {speed:g} раз"
    text = f"Имитатор: {source}, {minutes:.0f} мин, {pace}."
    if role in ROLE_NOTES:
        text += " " + ROLE_NOTES[role]
    if fault is None:
        return text + " Датчики исправны."
    start = f"с {fault.start_s / 60:.0f}-й минуты"
    sensor = SENSOR_NAMES[fault.sensor]
    if fault.kind == "offset":
        detail = f"смещение датчика {sensor} на {fault.magnitude:+g} °C"
    elif fault.kind == "drift":
        detail = f"дрейф датчика {sensor} {fault.magnitude:g} °C в минуту"
    else:
        detail = f"залипание датчика {sensor}"
    return f"{text} Внесена неисправность: {detail} {start}."


def to_messages(
    frame: pd.DataFrame,
    vehicle_id: str,
    fault: Fault | None = None,
    session_id: str | None = None,
    description: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Сообщения автомобиля по порядку, по одному на отсчет.

    Описание передается только в первом сообщении: сервис его запоминает.
    """
    frame = apply_fault(frame, fault)
    for index, row in enumerate(frame[list(SIGNAL_COLUMNS)].itertuples(index=False)):
        message: dict[str, Any] = {"vehicle_id": vehicle_id}
        if session_id is not None:
            message["session_id"] = session_id
        if description and index == 0:
            message["description"] = description
        message.update({name: round(float(value), 4) for name, value in zip(SIGNAL_COLUMNS, row)})
        yield message
