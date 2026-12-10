"""Настройки проекта: подключение к базе и описание сигналов датасета."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SQL_DIR = PROJECT_ROOT / "sql"
RAW_DATA_DIR = PROJECT_ROOT / "data" / "raw"
# Выбранный класс магнитов ротора: его пишет обновление хранилища признаков,
# а читает сервис, чтобы считать показатели магнитов по оценке ротора.
MAGNET_SERIES_PATH = PROJECT_ROOT / "data" / "samples" / "magnet_series.json"

# Зерно генераторов случайных чисел: разбиение, подбор гиперпараметров, бутстреп.
SEED = 42

load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class DbSettings:
    """Параметры подключения к PostgreSQL."""

    host: str
    port: int
    dbname: str
    user: str
    password: str

    @property
    def conninfo(self) -> str:
        """Строка подключения; значения с пробелами и кавычками экранируются."""
        return make_conninfo(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.user,
            password=self.password,
        )


def get_db_settings() -> DbSettings:
    """Читает параметры подключения из переменных окружения."""
    return DbSettings(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        # 5440: порт, на который PostgreSQL проброшен в docker-compose.yml.
        port=int(os.getenv("POSTGRES_PORT", "5440")),
        dbname=os.getenv("POSTGRES_DB", "motor"),
        user=os.getenv("POSTGRES_USER", "motor"),
        password=os.getenv("POSTGRES_PASSWORD", "motor_dev"),
    )


def get_redis_url() -> str:
    """Адрес Redis из переменной REDIS_URL. Пустая строка: Redis не используется."""
    return os.getenv("REDIS_URL", "")


# Датасет записан с частотой 2 Гц: одна строка на полсекунды.
SAMPLE_PERIOD_S = 0.5

RAW_SIGNALS: tuple[str, ...] = (
    "u_q",
    "coolant",
    "stator_winding",
    "u_d",
    "stator_tooth",
    "motor_speed",
    "i_d",
    "i_q",
    "pm",
    "stator_yoke",
    "ambient",
    "torque",
)
RAW_COLUMNS: tuple[str, ...] = RAW_SIGNALS + ("profile_id",)

TEMPERATURE_SIGNALS: tuple[str, ...] = (
    "ambient",
    "coolant",
    "stator_winding",
    "stator_tooth",
    "stator_yoke",
    "pm",
)

# Целевые переменные: температура магнитов ротора и температуры статора.
TARGET_ROTOR = "pm"
STATOR_TARGETS: tuple[str, ...] = ("stator_winding", "stator_tooth", "stator_yoke")

# Грубые физические границы сигналов. Значение вне границ считается сбоем измерения.
# Границы широкие: они отсеивают только явные сбои, а не редкие режимы работы.
PHYSICAL_LIMITS: dict[str, tuple[float, float]] = {
    "ambient": (-50.0, 100.0),
    "coolant": (-50.0, 150.0),
    "stator_winding": (-50.0, 250.0),
    "stator_tooth": (-50.0, 250.0),
    "stator_yoke": (-50.0, 250.0),
    "pm": (-50.0, 250.0),
    "motor_speed": (-20000.0, 20000.0),
    "torque": (-1000.0, 1000.0),
    "i_d": (-1000.0, 1000.0),
    "i_q": (-1000.0, 1000.0),
    "u_d": (-1000.0, 1000.0),
    "u_q": (-1000.0, 1000.0),
}

# Поиск сбоев температурных датчиков. Значение считается сбоем, если оно
# отличается от скользящей медианы больше чем на порог. Окно в 21 отсчет это
# 10 секунд: за такое время температура двигателя и жидкости заметно измениться
# не может, а сбои измерительного тракта длятся до 8 отсчетов.
# Параметры подобраны по данным, см. notebooks/01_data_preparation.ipynb.
SPIKE_WINDOW = 21
MAX_TEMP_SPIKE_C = 3.0

# Пропуски не длиннее этого числа отсчетов подряд восстанавливаются интерполяцией.
MAX_GAP_SAMPLES = 10
