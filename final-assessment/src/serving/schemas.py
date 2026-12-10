"""Формат сообщений: один отсчет сигналов автомобиля и ответ сервиса.

Одна и та же схема проверяет и запросы к API, и сообщения из Kafka.
Границы значений шире, чем config.PHYSICAL_LIMITS для очистки датасета: здесь
отсеиваются только заведомо испорченные данные, а не редкие режимы работы
двигателя, которого не было на стенде.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# Допустимые символы идентификаторов автомобиля и сессии: они попадают в ключи
# Redis, каналы и адреса API.
ID_PATTERN = r"^[A-Za-z0-9_.:-]+$"


class Sample(BaseModel):
    """Один отсчет сигналов, доступных диагностическому оборудованию из шины CAN."""

    model_config = ConfigDict(extra="forbid")

    vehicle_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=ID_PATTERN,
        description="Идентификатор автомобиля или диагностической сессии",
    )
    session_id: str | None = Field(
        default=None,
        max_length=64,
        pattern=ID_PATTERN,
        description=(
            "Идентификатор сессии. Новое значение начинает сессию заново. "
            "Если не задан, новой сессией считается отсчет со временем меньше предыдущего"
        ),
    )
    description: str | None = Field(
        default=None,
        max_length=300,
        description=(
            "Описание автомобиля или сессии для человека: что это за запись и что в ней "
            "особенного. Показывается в интерфейсе. Достаточно прислать один раз"
        ),
    )
    t_s: float = Field(ge=0, description="Время отсчета в секундах от начала сессии")
    ambient: float = Field(ge=-60, le=100, description="Температура воздуха, °C")
    coolant: float = Field(ge=-60, le=160, description="Температура охлаждающей жидкости, °C")
    motor_speed: float = Field(ge=-25000, le=25000, description="Обороты, об/мин")
    torque: float = Field(ge=-2000, le=2000, description="Момент, Н·м")
    i_s: float = Field(ge=0, le=2000, description="Модуль тока, А")
    u_s: float = Field(ge=0, le=2000, description="Модуль напряжения, В")
    stator_winding: float = Field(ge=-60, le=300, description="Датчик обмотки статора, °C")
    stator_tooth: float = Field(ge=-60, le=300, description="Датчик зубца статора, °C")
    stator_yoke: float = Field(ge=-60, le=300, description="Датчик ярма статора, °C")
    reference_pm: float | None = Field(
        default=None,
        ge=-60,
        le=300,
        description="Измеренная температура ротора, если она известна (стенд, имитатор)",
    )


class SensorStatus(BaseModel):
    """Результат проверки одного датчика статора."""

    measured: float = Field(description="Показание датчика, °C")
    predicted: float = Field(description="Прогноз показания по остальным сигналам, °C")
    residual: float = Field(description="Сглаженное расхождение, °C")
    threshold: float = Field(description="Порог срабатывания, °C")
    alarm: bool = Field(description="Расхождение превысило порог")


class VehicleInfo(BaseModel):
    """Автомобиль, от которого сервис получал данные."""

    vehicle_id: str
    description: str | None = Field(description="Описание, присланное вместе с данными")
    session_id: str | None = Field(description="Текущая сессия")
    last_t_s: float | None = Field(description="Время последнего отсчета в сессии, секунды")


class MagnetStatus(BaseModel):
    """Состояние магнитов ротора по оценке температуры и каталогам производителей."""

    series: str = Field(description="Температурный класс магнитов, принятый по допущению")
    tmax_c: float = Field(description="Предельная рабочая температура класса, °C")
    margin_c: float = Field(description="Запас оценки ротора до предела, °C")
    remanence_loss_pct: float = Field(
        description="Потеря остаточной индукции относительно 20 °C, %"
    )
    warning: bool = Field(
        description="Запас по оценке меньше порога предупреждения: магниты близки к пределу"
    )
    warning_margin_c: float = Field(
        description=(
            "Порог предупреждения по запасу, °C: резерв времени плюс поправка на ошибку оценки"
        )
    )
    time_reserve_c: float = Field(
        description=(
            "Резерв времени, °C: при самом быстром нагреве в данных это больше 5 минут до предела"
        )
    )
    error_allowance_c: float = Field(
        description=(
            "Поправка на ошибку оценки, °C: на горячем роторе модель занижает температуру "
            "и завышает запас"
        )
    )


class StreamSample(Sample):
    """Отсчет из Kafka: идентификатор сессии обязателен.

    Без него повторную доставку старого отсчета нельзя отличить от начала новой
    сессии, а журнал прогнозов не различает две сессии одного автомобиля.
    """

    session_id: str = Field(
        min_length=1,
        max_length=64,
        pattern=ID_PATTERN,
        description="Идентификатор сессии. Новое значение начинает сессию заново",
    )


class Estimate(BaseModel):
    """Ответ сервиса на один отсчет."""

    vehicle_id: str
    session_id: str | None = None
    t_s: float
    rotor_estimate: float = Field(description="Оценка температуры ротора, °C")
    magnet: MagnetStatus | None = Field(
        default=None,
        description="Запас до предела магнитов и потеря индукции, если известны свойства магнитов",
    )
    model_used: str = Field(description="Какая модель дала оценку: основная или резервная")
    low_confidence: bool = Field(
        description=(
            "Оценка менее точна: идет накопление истории после подключения "
            "или сработала проверка датчика"
        )
    )
    elapsed_s: float = Field(description="Время с момента подключения, секунды")
    warmup_left_s: float = Field(
        description=(
            "Сколько секунд еще идет накопление истории после подключения; "
            "0, если история накоплена"
        )
    )
    sensor_alarm: bool = Field(description="Сработала проверка хотя бы одного датчика статора")
    suspect_sensor: str | None = Field(
        description="Датчик с наибольшим расхождением, если проверка сработала"
    )
    sensors: dict[str, SensorStatus]
    reference_pm: float | None = None
