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

import pandas as pd

from src.config import PROJECT_ROOT, STATOR_TARGETS
from src.models.sensor_check import FAULT_KINDS, inject_fault

SAMPLE_PATH = PROJECT_ROOT / "data" / "samples" / "session_sample.csv"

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


def load_session(conn, profile_id: int) -> pd.DataFrame:
    """Читает сессию из слоя enriched в формате сообщений автомобиля."""
    from src.db import read_frame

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


def apply_fault(frame: pd.DataFrame, fault: Fault | None) -> pd.DataFrame:
    """Возвращает сессию с внесенной неисправностью датчика."""
    if fault is None:
        return frame
    result = frame.copy()
    result[fault.sensor] = inject_fault(
        frame[fault.sensor], frame["t_s"], fault.kind, fault.start_s, fault.magnitude
    )
    return result


def to_messages(
    frame: pd.DataFrame,
    vehicle_id: str,
    fault: Fault | None = None,
    session_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Сообщения автомобиля по порядку, по одному на отсчет."""
    frame = apply_fault(frame, fault)
    for row in frame[list(SIGNAL_COLUMNS)].itertuples(index=False):
        message: dict[str, Any] = {"vehicle_id": vehicle_id}
        if session_id is not None:
            message["session_id"] = session_id
        message.update({name: round(float(value), 4) for name, value in zip(SIGNAL_COLUMNS, row)})
        yield message
