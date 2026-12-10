"""Ядро обслуживания: один отсчет сигналов на входе, оценка и состояние датчиков на выходе.

Каждый датчик статора сверяется с прогнозом модели проверки. Если расхождение
какого-то датчика превысило порог, оценку ротора дает резервная модель без
датчиков статора: основная почти один к одному повторяет ошибку датчика обмотки.
Состояние автомобиля сохраняется в словарь, поэтому его можно держать во внешнем хранилище.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from src.config import MAGNET_SERIES_PATH, STATOR_TARGETS
from src.features.build import FeatureState
from src.features.magnet_physics import magnet_indicators
from src.models.runtime import MODELS_DIR, OnnxPredictor, load_card, load_models
from src.models.sensor_check import SensorCheck

MAIN_MODEL = "rotor_pm"
FALLBACK_MODEL = "rotor_pm_fallback"
# Предупреждение о нагреве магнитов: запас до предела по оценке ротора меньше
# резерва времени (при самом быстром нагреве в данных больше 5 минут до предела)
# плюс поправка на занижение оценки горячего ротора. Обоснование в ноутбуке 04, раздел 7.
MAGNET_TIME_RESERVE_C = 15.0
MAGNET_ERROR_ALLOWANCE_C = 8.0
MAGNET_WARNING_MARGIN_C = MAGNET_TIME_RESERVE_C + MAGNET_ERROR_ALLOWANCE_C

# Время после подключения, в течение которого оценка ротора менее точна:
# скользящие средние еще не накопились. По ноутбуку 04 разница с ошибкой
# при полной истории опускается ниже 1 °C через 20-40 минут.
WARMUP_S = 1200.0


@dataclass
class VehicleState:
    """Все, что сервис помнит об одном автомобиле между отсчетами."""

    features: FeatureState
    checks: dict[str, SensorCheck]
    first_t: float | None = None
    last_t: float | None = None
    session_id: str | None = None
    description: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Состояние в виде словаря, который можно сохранить в JSON."""
        return {
            "features": self.features.to_dict(),
            "checks": {name: check.to_dict() for name, check in self.checks.items()},
            "first_t": self.first_t,
            "last_t": self.last_t,
            "session_id": self.session_id,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VehicleState":
        """Восстанавливает состояние из словаря to_dict."""
        return cls(
            features=FeatureState.from_dict(data["features"]),
            checks={name: SensorCheck.from_dict(item) for name, item in data["checks"].items()},
            first_t=data["first_t"],
            last_t=data["last_t"],
            session_id=data.get("session_id"),
            description=data.get("description"),
        )


@dataclass
class Engine:
    """Модели и правила обработки отсчета. Собственного состояния не имеет."""

    models: dict[str, OnnxPredictor]
    card: dict[str, Any]
    magnets: dict[str, Any] | None = None
    thresholds: dict[str, float] = field(init=False)
    residual_tau_s: dict[str, float] = field(init=False)

    def __post_init__(self) -> None:
        self.thresholds, self.residual_tau_s = {}, {}
        for sensor in STATOR_TARGETS:
            check = self.card["models"][f"check_{sensor}"]["sensor_check"]
            self.thresholds[sensor] = float(check["alarm_threshold_c"])
            self.residual_tau_s[sensor] = float(check["residual_tau_s"])

    @classmethod
    def load(cls, models_dir: Path = MODELS_DIR) -> "Engine":
        """Загружает модели с проверкой контрольных сумм и контрольных примеров."""
        magnets = None
        if MAGNET_SERIES_PATH.exists():
            magnets = json.loads(MAGNET_SERIES_PATH.read_text(encoding="utf-8"))
        return cls(models=load_models(models_dir), card=load_card(models_dir), magnets=magnets)

    def magnet_status(self, rotor_c: float) -> dict[str, Any] | None:
        """Запас до предела магнитов и потеря остаточной индукции по оценке ротора."""
        if not self.magnets:
            return None
        tmax = self.magnets["tmax_c"]
        margin, loss = magnet_indicators(rotor_c, tmax, self.magnets["alpha_br_pct_per_c"])
        return {
            "series": self.magnets["series"],
            "tmax_c": tmax,
            "margin_c": margin,
            "remanence_loss_pct": loss,
            "warning": bool(margin < MAGNET_WARNING_MARGIN_C),
            "warning_margin_c": MAGNET_WARNING_MARGIN_C,
            "time_reserve_c": MAGNET_TIME_RESERVE_C,
            "error_allowance_c": MAGNET_ERROR_ALLOWANCE_C,
        }

    def new_state(self) -> VehicleState:
        """Состояние для автомобиля, от которого еще не было отсчетов."""
        return VehicleState(
            features=FeatureState(self.card["time_constants_s"]),
            checks={
                sensor: SensorCheck(self.thresholds[sensor], self.residual_tau_s[sensor])
                for sensor in STATOR_TARGETS
            },
        )

    def process(
        self, state: VehicleState, sample: Mapping[str, Any]
    ) -> tuple[dict[str, Any] | None, VehicleState]:
        """Обрабатывает один отсчет. Возвращает ответ и обновленное состояние.

        Когда начинается новая сессия, состояние сбрасывается:
        - если в отсчете задан идентификатор сессии, новой сессией считается
          смена этого идентификатора;
        - если не задан, новой сессией считается отсчет со временем меньше
          предыдущего.

        Отсчет той же сессии, который не новее уже обработанного, считается
        повторной доставкой: он пропускается, вместо ответа возвращается None.
        Без идентификатора сессии повтором считается только отсчет с тем же
        временем, что у последнего. Так повтор сообщения не искажает сглаженные признаки.
        """
        t_s = float(sample["t_s"])
        advanced = self._advance_session(state, sample, t_s)
        if advanced is None:
            return None, state
        state = advanced

        features = state.features.update(sample, t_s)
        for sensor in STATOR_TARGETS:
            features[sensor] = float(sample[sensor])
        sensors = self._check_sensors(state, features, sample, t_s)
        sensor_alarm = any(item["alarm"] for item in sensors.values())

        model_used = FALLBACK_MODEL if sensor_alarm else MAIN_MODEL
        rotor_estimate = self.models[model_used].predict_one(features)
        elapsed = t_s - state.first_t
        warmup_left = max(WARMUP_S - elapsed, 0.0)
        result = {
            "vehicle_id": sample.get("vehicle_id", ""),
            "session_id": sample.get("session_id"),
            "t_s": t_s,
            "rotor_estimate": rotor_estimate,
            "magnet": self.magnet_status(rotor_estimate),
            "model_used": model_used,
            "low_confidence": bool(sensor_alarm or warmup_left > 0),
            "elapsed_s": elapsed,
            "warmup_left_s": warmup_left,
            "sensor_alarm": sensor_alarm,
            "suspect_sensor": self._suspect_sensor(sensors) if sensor_alarm else None,
            "sensors": sensors,
            "reference_pm": sample.get("reference_pm"),
        }
        return result, state

    def _advance_session(
        self, state: VehicleState, sample: Mapping[str, Any], t_s: float
    ) -> VehicleState | None:
        """Относит отсчет к текущей или новой сессии; None для повторного отсчета."""
        session_id = sample.get("session_id")
        if state.last_t is not None:
            new_session = session_id != state.session_id or (
                session_id is None and t_s < state.last_t
            )
            if new_session:
                # Описание автомобиля переживает смену сессии.
                description = state.description
                state = self.new_state()
                state.description = description
            elif t_s <= state.last_t:
                return None
        if sample.get("description"):
            state.description = sample["description"]
        if state.first_t is None:
            state.first_t = t_s
            state.session_id = session_id
        state.last_t = t_s
        return state

    def _check_sensors(
        self,
        state: VehicleState,
        features: Mapping[str, float],
        sample: Mapping[str, Any],
        t_s: float,
    ) -> dict[str, dict[str, Any]]:
        """Сверяет каждый датчик статора с прогнозом его модели проверки."""
        sensors: dict[str, dict[str, Any]] = {}
        for sensor in STATOR_TARGETS:
            predicted = self.models[f"check_{sensor}"].predict_one(features)
            outcome = state.checks[sensor].update(sample[sensor], predicted, t_s)
            sensors[sensor] = {
                "measured": float(sample[sensor]),
                "predicted": predicted,
                "residual": float(outcome["smoothed"]),
                "threshold": self.thresholds[sensor],
                "alarm": bool(outcome["alarm"]),
            }
        return sensors

    @staticmethod
    def _suspect_sensor(sensors: Mapping[str, Mapping[str, Any]]) -> str:
        """Датчик с наибольшим расхождением относительно своего порога.

        Неисправный датчик искажает и проверки соседних датчиков, поэтому
        сработать могут несколько проверок сразу.
        """
        return max(sensors, key=lambda s: abs(sensors[s]["residual"]) / sensors[s]["threshold"])
