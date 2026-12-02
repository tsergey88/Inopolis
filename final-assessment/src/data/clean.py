"""Очистка одной сессии записи: дубликаты, выбросы, пропуски."""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from src.config import (
    MAX_GAP_SAMPLES,
    MAX_TEMP_SPIKE_C,
    PHYSICAL_LIMITS,
    RAW_SIGNALS,
    SAMPLE_PERIOD_S,
    TEMPERATURE_SIGNALS,
)

# Окно скользящей медианы для поиска одиночных всплесков температуры.
SPIKE_WINDOW = 5


@dataclass
class CleaningReport:
    """Сколько и чего исправлено в сессии."""

    profile_id: int
    rows_in: int = 0
    duplicates_removed: int = 0  # повторы по row_id (повторная загрузка файла)
    repeated_rows: int = 0       # соседние строки с одинаковыми значениями, не удаляются
    out_of_range: int = 0        # значения вне физических границ
    spikes: int = 0              # всплески температуры
    interpolated: int = 0        # значения, восстановленные интерполяцией
    rows_dropped: int = 0        # строки, которые восстановить не удалось
    rows_out: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def _interpolate_short_gaps(series: pd.Series, max_gap: int) -> pd.Series:
    """Линейно заполняет пропуски длиной не больше max_gap отсчетов.

    Длинные пропуски остаются пустыми целиком: частично восстановленный
    длинный разрыв выглядел бы как достоверные данные.
    Пропуски в начале и в конце ряда не заполняются.
    """
    is_missing = series.isna()
    if not is_missing.any():
        return series
    # Номер серии: растет на каждом непустом значении, поэтому пропуски,
    # идущие подряд, получают один номер.
    run_id = (~is_missing).cumsum()
    run_length = is_missing.groupby(run_id).transform("sum")
    filled = series.interpolate(method="linear", limit_area="inside")
    filled[is_missing & (run_length > max_gap)] = np.nan
    return filled


def clean_session(
    df: pd.DataFrame,
    *,
    limits: dict[str, tuple[float, float]] = PHYSICAL_LIMITS,
    max_temp_spike: float = MAX_TEMP_SPIKE_C,
    max_gap: int = MAX_GAP_SAMPLES,
) -> tuple[pd.DataFrame, CleaningReport]:
    """Очищает строки одной сессии.

    На входе: столбцы row_id, profile_id и сигналы датасета.
    На выходе: те же столбцы плюс step (номер отсчета) и t_s (секунды от начала).

    Строки не сдвигаются по времени: номер отсчета присваивается до удаления,
    поэтому удаленная строка оставляет честный разрыв во времени.
    """
    signals = list(RAW_SIGNALS)
    profile_id = int(df["profile_id"].iloc[0]) if len(df) else -1
    report = CleaningReport(profile_id=profile_id, rows_in=len(df))
    if df.empty:
        return df.assign(step=pd.Series(dtype=int), t_s=pd.Series(dtype=float)), report

    # 1. Дубликаты по ключу строки.
    df = df.sort_values("row_id", kind="stable")
    duplicated = df.duplicated(subset="row_id", keep="first")
    report.duplicates_removed = int(duplicated.sum())
    df = df.loc[~duplicated].reset_index(drop=True)

    # Одинаковые соседние строки только считаем: в установившемся режиме они
    # возможны, а удаление сломало бы равномерную сетку времени.
    data = df[signals].astype(float)
    report.repeated_rows = int((data.diff().abs().sum(axis=1) == 0).iloc[1:].sum())

    # Ось времени фиксируется до удаления строк.
    df["step"] = np.arange(len(df), dtype=int)
    df["t_s"] = df["step"] * SAMPLE_PERIOD_S

    # 2. Значения вне физических границ.
    for name, (low, high) in limits.items():
        if name not in data:
            continue
        bad = (data[name] < low) | (data[name] > high)
        report.out_of_range += int(bad.sum())
        data.loc[bad, name] = np.nan

    # 3. Всплески температуры: отклонение от скользящей медианы больше порога.
    for name in TEMPERATURE_SIGNALS:
        if name not in data:
            continue
        median = data[name].rolling(SPIKE_WINDOW, center=True, min_periods=1).median()
        spike = (data[name] - median).abs() > max_temp_spike
        report.spikes += int(spike.sum())
        data.loc[spike, name] = np.nan

    # 4. Короткие пропуски восстанавливаем, строки с длинными удаляем.
    missing_total = int(data.isna().sum().sum())
    for name in signals:
        data[name] = _interpolate_short_gaps(data[name], max_gap)
    report.interpolated = missing_total - int(data.isna().sum().sum())

    df[signals] = data
    incomplete = df[signals].isna().any(axis=1)
    report.rows_dropped = int(incomplete.sum())
    df = df.loc[~incomplete].reset_index(drop=True)
    report.rows_out = len(df)
    return df, report
