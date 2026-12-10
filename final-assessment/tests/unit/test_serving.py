"""Тесты ядра обслуживания на примере реальной сессии и выгруженных моделях."""

import json

import numpy as np
import pytest

from src.features.build import FeatureState, derived_from_magnitudes, derived_signals
from src.models.sensor_check import SensorCheck
from src.serving.engine import FALLBACK_MODEL, MAIN_MODEL, WARMUP_S, Engine, VehicleState
from src.serving.state import InferenceService, InMemoryStateStore, RedisStateStore
from streaming.simulator import Fault, apply_fault, load_sample, to_messages


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine.load()


@pytest.fixture(scope="module")
def messages() -> list[dict]:
    """Сорок минут реальной сессии, каждый десятый отсчет."""
    return list(to_messages(load_sample(), "car-1"))[::10]


def run(engine: Engine, stream: list[dict]) -> list[dict]:
    service = InferenceService(engine, InMemoryStateStore())
    return [service.handle(message) for message in stream]


def test_derived_from_magnitudes_matches_dq_formulas():
    dq = {"i_d": -30.0, "i_q": 40.0, "u_d": 60.0, "u_q": 80.0, "motor_speed": -2000.0, "torque": 55.0}
    from_dq = derived_signals(dq)
    from_magnitudes = derived_from_magnitudes(
        {"i_s": 50.0, "u_s": 100.0, "motor_speed": -2000.0, "torque": 55.0}
    )

    assert from_magnitudes == pytest.approx(from_dq)


def test_feature_state_accepts_vehicle_message(messages):
    features = FeatureState().update(messages[0], messages[0]["t_s"])

    assert features["i_s_sq"] == pytest.approx(messages[0]["i_s"] ** 2)
    assert features["speed_abs"] == pytest.approx(abs(messages[0]["motor_speed"]))


def test_estimate_is_close_to_measured_rotor_temperature(engine, messages):
    results = run(engine, messages)
    error = np.array([abs(r["rotor_estimate"] - r["reference_pm"]) for r in results])

    # Типичная сессия из тестовой выборки: средняя ошибка на этом отрезке 4,6 градуса.
    assert error.mean() < 6.0
    assert all(r["model_used"] == MAIN_MODEL for r in results)
    assert not any(r["sensor_alarm"] for r in results)


def test_low_confidence_during_warmup(engine, messages):
    results = run(engine, messages)

    assert results[0]["low_confidence"]
    assert results[0]["elapsed_s"] == 0.0
    late = [r for r in results if r["elapsed_s"] >= WARMUP_S]
    assert late and not any(r["low_confidence"] for r in late)


def test_sensor_fault_switches_to_fallback_model(engine):
    fault = Fault(sensor="stator_winding", kind="offset", start_s=600.0, magnitude=20.0)
    stream = list(to_messages(load_sample(), "car-1", fault))[::10]

    results = run(engine, stream)
    before = [r for r in results if r["t_s"] < 600.0]
    after = [r for r in results if r["t_s"] > 660.0]

    assert not any(r["sensor_alarm"] for r in before)
    assert all(r["sensor_alarm"] for r in after)
    assert all(r["model_used"] == FALLBACK_MODEL for r in after)
    assert all(r["low_confidence"] for r in after)
    assert all(r["suspect_sensor"] == "stator_winding" for r in after)


def test_fallback_protects_estimate_from_faulty_sensor(engine, messages):
    """При неисправном датчике резервная модель ошибается меньше, чем ошиблась бы основная."""
    fault = Fault(sensor="stator_winding", kind="offset", start_s=600.0, magnitude=20.0)
    faulty = list(to_messages(load_sample(), "car-1", fault))[::10]
    results = run(engine, faulty)
    after = [r for r in results if r["t_s"] > 660.0]
    fallback_error = np.mean([abs(r["rotor_estimate"] - r["reference_pm"]) for r in after])

    assert fallback_error < 15.0


def test_time_going_backwards_starts_new_session(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    for message in messages[:50]:
        service.handle(message)

    restarted = service.handle(messages[0])

    assert restarted["elapsed_s"] == 0.0


def test_vehicles_do_not_share_state(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    for message in messages[:100]:
        service.handle(message)

    other = service.handle({**messages[100], "vehicle_id": "car-2"})

    assert other["elapsed_s"] == 0.0
    assert service.handle(messages[100])["elapsed_s"] > 0.0


def test_state_roundtrip_gives_same_answers(engine, messages):
    """Состояние переживает сохранение в JSON: так оно хранится в Redis."""
    state = engine.new_state()
    for message in messages[:60]:
        _, state = engine.process(state, message)

    restored = VehicleState.from_dict(json.loads(json.dumps(state.to_dict())))
    expected, _ = engine.process(state, messages[60])
    actual, _ = engine.process(restored, messages[60])

    assert actual["rotor_estimate"] == pytest.approx(expected["rotor_estimate"])
    assert actual["sensors"]["stator_tooth"]["residual"] == pytest.approx(
        expected["sensors"]["stator_tooth"]["residual"]
    )


def test_sensor_check_roundtrip():
    check = SensorCheck(threshold=2.0, tau_s=30.0)
    check.update(50.0, 49.0, 0.0)

    restored = SensorCheck.from_dict(check.to_dict())

    assert restored.update(51.0, 49.0, 1.0) == check.update(51.0, 49.0, 1.0)


def test_service_reset(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    service.handle(messages[0])

    assert service.reset("car-1") is True
    assert service.reset("car-1") is False


class FakeRedis:
    """Минимальная замена клиента Redis для проверки хранилища состояния."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int] = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ex=None):
        self.data[key] = value
        self.ttl[key] = ex

    def delete(self, key):
        return 1 if self.data.pop(key, None) is not None else 0

    def scan_iter(self, match):
        prefix = match.rstrip("*")
        return iter([key for key in self.data if key.startswith(prefix)])


def test_redis_state_store_gives_same_answers_as_memory(engine, messages):
    fake = FakeRedis()
    in_redis = InferenceService(engine, RedisStateStore(fake, ttl_s=60))
    in_memory = InferenceService(engine, InMemoryStateStore())

    for message in messages[:80]:
        expected = in_memory.handle(message)
        actual = in_redis.handle(message)

    assert actual["rotor_estimate"] == pytest.approx(expected["rotor_estimate"])
    assert list(fake.data) == ["vehicle_state:car-1"]
    assert in_redis.vehicles() == in_memory.vehicles()
    assert [item["vehicle_id"] for item in in_redis.vehicles()] == ["car-1"]
    assert fake.ttl["vehicle_state:car-1"] == 60
    assert in_redis.reset("car-1") is True
    assert fake.data == {}


def test_fault_validation():
    with pytest.raises(ValueError, match="Неизвестный датчик"):
        Fault(sensor="pm", kind="offset", start_s=0.0)
    with pytest.raises(ValueError, match="Неизвестный вид"):
        Fault(sensor="stator_yoke", kind="noise", start_s=0.0)


def test_apply_fault_changes_only_one_sensor():
    frame = load_sample()
    fault = Fault(sensor="stator_yoke", kind="stuck", start_s=300.0)

    faulty = apply_fault(frame, fault)

    assert faulty["stator_yoke"][frame["t_s"] >= 300.0].nunique() == 1
    np.testing.assert_array_equal(faulty["stator_tooth"], frame["stator_tooth"])
    assert apply_fault(frame, None) is frame


def test_messages_have_vehicle_signals_only():
    message = next(to_messages(load_sample(), "car-9"))

    assert message["vehicle_id"] == "car-9"
    assert not {"i_d", "i_q", "u_d", "u_q"} & set(message)
    assert {"i_s", "u_s", "reference_pm", "t_s"} <= set(message)


def test_new_session_id_resets_state(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    for message in messages[:50]:
        service.handle({**message, "session_id": "a"})

    # Время продолжает расти, но сессия другая: история начинается заново.
    restarted = service.handle({**messages[50], "session_id": "b"})

    assert restarted["elapsed_s"] == 0.0
    assert restarted["session_id"] == "b"


def test_repeated_sample_in_session_is_skipped(engine, messages):
    """Повторная доставка отсчета не меняет состояние и не дает ответа."""
    service = InferenceService(engine, InMemoryStateStore())
    for message in messages[:50]:
        service.handle({**message, "session_id": "a"})
    expected = service.handle({**messages[50], "session_id": "a"})

    clean = InferenceService(engine, InMemoryStateStore())
    for message in messages[:50]:
        clean.handle({**message, "session_id": "a"})
    assert clean.handle({**messages[49], "session_id": "a"}) is None
    assert clean.handle({**messages[40], "session_id": "a"}) is None
    actual = clean.handle({**messages[50], "session_id": "a"})

    assert actual["rotor_estimate"] == pytest.approx(expected["rotor_estimate"])


def test_buffered_store_saves_only_on_flush(engine, messages):
    from src.serving.state import BufferedStateStore

    inner = InMemoryStateStore()
    buffered = BufferedStateStore(inner)
    service = InferenceService(engine, buffered)

    service.handle(messages[0])
    second = service.handle(messages[1])
    assert second["elapsed_s"] > 0.0          # в пределах пакета состояние видно
    assert inner.get("car-1") is None         # но в хранилище еще не записано

    buffered.discard()
    assert service.handle(messages[1])["elapsed_s"] == 0.0   # изменения отброшены

    assert buffered.list_ids() == ["car-1"]   # несохраненные состояния тоже видны
    assert buffered.flush() == 1
    assert inner.get("car-1") is not None
    assert buffered.list_ids() == ["car-1"]
    assert buffered.flush() == 0
    assert buffered.delete("car-1") is True


def test_description_is_remembered_and_survives_new_session(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    service.handle({**messages[0], "session_id": "a", "description": "Стенд, смещение датчика"})
    service.handle({**messages[1], "session_id": "a"})

    info = service.vehicles()[0]
    assert info["description"] == "Стенд, смещение датчика"
    assert info["session_id"] == "a"
    assert info["last_t_s"] == messages[1]["t_s"]

    # Новая сессия без описания: прежнее описание сохраняется.
    service.handle({**messages[0], "session_id": "b"})
    assert service.vehicles()[0]["description"] == "Стенд, смещение датчика"

    # Новое описание заменяет прежнее.
    service.handle({**messages[1], "session_id": "b", "description": "Другая запись"})
    assert service.vehicles()[0]["description"] == "Другая запись"


def test_vehicle_without_description(engine, messages):
    service = InferenceService(engine, InMemoryStateStore())
    service.handle(messages[0])

    assert service.vehicles()[0]["description"] is None


def test_describe_session():
    from streaming.simulator import describe

    clean = describe("стендовая запись, сессия 26", 4800, 20)
    offset = describe("сессия 26", 4800, 30, Fault("stator_winding", "offset", 1500.0, 15.0))
    drift = describe("сессия 26", 1200, 1, Fault("stator_yoke", "drift", 60.0, 2.0))
    stuck = describe("сессия 26", 1200, 0, Fault("stator_tooth", "stuck", 600.0))

    assert clean == "Имитатор: стендовая запись, сессия 26, 40 мин, ускорение в 20 раз. Датчики исправны."
    assert "смещение датчика обмотки статора на +15 °C с 25-й минуты" in offset
    assert "в реальном времени" in drift and "дрейф датчика ярма статора 2 °C в минуту" in drift
    assert "без пауз" in stuck and "залипание датчика зубца статора с 10-й минуты" in stuck
    assert all(len(text) <= 300 for text in (clean, offset, drift, stuck))


def test_description_is_sent_only_in_first_message():
    stream = list(to_messages(load_sample(), "car-1", session_id="s", description="Описание"))[:3]

    assert stream[0]["description"] == "Описание"
    assert "description" not in stream[1] and "description" not in stream[2]


def test_description_says_whether_session_was_used_for_training():
    from streaming.simulator import describe

    test = describe("сессия 26", 4800, 20, role="test")
    train = describe("сессия 2", 4800, 20, Fault("stator_winding", "offset", 1500.0, 15.0), role="train")
    synthetic = describe("синтетические данные", 4800, 20, role="synthetic")

    assert "модель на ней не обучалась" in test
    assert "модель ее видела, ошибка на экране занижена" in train
    assert "не настоящий двигатель" in synthetic and "ненадежны" in synthetic
    assert all(len(text) <= 300 for text in (test, train, synthetic))


def test_session_role_from_split_file(tmp_path):
    import json

    from streaming.simulator import SAMPLE_SESSION, session_role

    path = tmp_path / "split.json"
    path.write_text(json.dumps({"train": [1, 2], "test": [3]}), encoding="utf-8")

    assert session_role(3, path) == "test"
    assert session_role(1, path) == "train"
    assert session_role(99, path) is None
    assert session_role(3, tmp_path / "missing.json") is None
    # Файл-пример взят из тестовой сессии: по настоящему разбиению проекта.
    assert session_role(SAMPLE_SESSION) == "test"


def test_synthetic_vehicle_is_outside_training_data(engine):
    """На синтетическом двигателе сообщения проходят проверку формата,
    но оценка заметно хуже, чем на стендовой записи: это ожидаемо."""
    from src.serving.schemas import Sample
    from streaming.simulator import load_synthetic

    frame = load_synthetic(n_rows=2400, seed=7)
    stream = list(to_messages(frame, "sim-synthetic", session_id="s"))[::10]
    for message in stream[:20]:
        Sample.model_validate(message)

    results = run(engine, stream)
    synthetic_error = np.mean([abs(r["rotor_estimate"] - r["reference_pm"]) for r in results])
    real = run(engine, list(to_messages(load_sample(), "car-1"))[::10])
    real_error = np.mean([abs(r["rotor_estimate"] - r["reference_pm"]) for r in real])

    assert not {"i_d", "i_q", "u_d", "u_q"} & set(stream[0])
    assert synthetic_error > 2 * real_error


def test_magnet_status_in_estimate(engine, messages):
    """Показатели магнитов считаются по оценке ротора и выбранному классу магнитов."""
    results = run(engine, messages[:5])
    magnet = results[-1]["magnet"]

    assert engine.magnets is not None
    assert magnet["series"] == engine.magnets["series"]
    assert magnet["margin_c"] + results[-1]["rotor_estimate"] == pytest.approx(engine.magnets["tmax_c"])


def test_magnet_status_numbers(engine):
    """Класс H: предел 120 °C, коэффициент -0,11 %/°C. При 100 °C запас 20 °C, потеря 8,8 %."""
    magnets = {"series": "H", "tmax_c": 120.0, "alpha_br_pct_per_c": -0.11}
    bare = Engine(models=engine.models, card=engine.card, magnets=magnets)

    status = bare.magnet_status(100.0)
    hotter = bare.magnet_status(130.0)

    assert status["margin_c"] == 20.0
    assert status["remanence_loss_pct"] == pytest.approx(8.8)
    assert hotter["margin_c"] == -10.0


@pytest.mark.parametrize("rotor_c, warning", [(90.0, False), (97.0, False), (97.5, True), (110.0, True)])
def test_magnet_warning_threshold(engine, rotor_c, warning):
    """Порог 23 °C: 15 °C резерва времени и 8 °C поправки на ошибку оценки."""
    magnets = {"series": "H", "tmax_c": 120.0, "alpha_br_pct_per_c": -0.11}
    status = Engine(models=engine.models, card=engine.card, magnets=magnets).magnet_status(rotor_c)

    assert status["warning_margin_c"] == status["time_reserve_c"] + status["error_allowance_c"] == 23.0
    assert status["warning"] is warning


def test_magnet_status_without_catalog_data(engine):
    bare = Engine(models=engine.models, card=engine.card, magnets=None)

    assert bare.magnet_status(80.0) is None
