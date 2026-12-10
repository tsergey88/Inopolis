"""Тесты REST API и WebSocket."""

import pytest
from fastapi.testclient import TestClient

from api.main import MAX_BATCH, create_app
from src.serving.engine import FALLBACK_MODEL, MAIN_MODEL, WARMUP_S
from src.serving.state import InferenceService, InMemoryStateStore
from streaming.simulator import Fault, load_sample, to_messages


@pytest.fixture
def client(engine):
    app = create_app(service=InferenceService(engine, InMemoryStateStore()))
    with TestClient(app) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["state_store"] == "memory"
    assert "rotor_pm" in body["models"]


def test_models_list(client):
    response = client.get("/models")

    assert response.status_code == 200
    by_name = {item["name"]: item for item in response.json()}
    assert by_name["rotor_pm"]["target"] == "pm"
    assert by_name["rotor_pm"]["n_features"] == 44
    assert by_name["rotor_pm"]["alarm_threshold_c"] is None
    assert by_name["check_stator_winding"]["alarm_threshold_c"] > 0


def test_predict_returns_estimate(client, messages):
    response = client.post("/predict", json=messages[0])

    assert response.status_code == 200
    body = response.json()
    assert body["vehicle_id"] == "car-1"
    assert body["model_used"] == MAIN_MODEL
    assert body["low_confidence"] is True
    assert body["warmup_left_s"] == WARMUP_S
    assert set(body["sensors"]) == {"stator_winding", "stator_tooth", "stator_yoke"}
    assert abs(body["rotor_estimate"] - messages[0]["reference_pm"]) < 15
    magnet = body["magnet"]
    assert magnet["warning"] is (magnet["margin_c"] < magnet["warning_margin_c"])
    assert magnet["warning_margin_c"] == magnet["time_reserve_c"] + magnet["error_allowance_c"]


def test_predict_keeps_history_between_requests(client, messages):
    for message in messages[:30]:
        body = client.post("/predict", json=message).json()

    assert body["elapsed_s"] == pytest.approx(messages[29]["t_s"])


def test_predict_without_reference_temperature(client, messages):
    message = {k: v for k, v in messages[0].items() if k != "reference_pm"}

    body = client.post("/predict", json=message).json()

    assert body["reference_pm"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"coolant": 900.0},  # температура вне допустимых границ
        {"i_s": -5.0},  # модуль тока не бывает отрицательным
        {"t_s": -1.0},  # отрицательное время
        {"vehicle_id": ""},  # пустой идентификатор
        {"vehicle_id": "car 1; DROP"},  # недопустимые символы
        {"torque": "много"},  # не число
        {"unknown_signal": 1.0},  # лишнее поле
    ],
)
def test_predict_rejects_invalid_sample(client, messages, change):
    response = client.post("/predict", json={**messages[0], **change})

    assert response.status_code == 422


def test_predict_rejects_missing_signal(client, messages):
    message = {k: v for k, v in messages[0].items() if k != "stator_tooth"}

    response = client.post("/predict", json=message)

    assert response.status_code == 422
    assert "stator_tooth" in response.text


def test_batch_matches_single_requests(client, engine, messages):
    batch = client.post("/predict/batch", json=messages[:40]).json()

    other = TestClient(create_app(service=InferenceService(engine, InMemoryStateStore())))
    with other:
        single = [other.post("/predict", json=message).json() for message in messages[:40]]

    assert len(batch) == 40
    assert batch[-1]["rotor_estimate"] == pytest.approx(single[-1]["rotor_estimate"])


def test_batch_limits(client, messages):
    assert client.post("/predict/batch", json=[]).status_code == 422
    too_many = [messages[0]] * (MAX_BATCH + 1)
    assert client.post("/predict/batch", json=too_many).status_code == 422


def test_batch_with_faulty_sensor_uses_fallback(client):
    fault = Fault(sensor="stator_tooth", kind="offset", start_s=300.0, magnitude=-20.0)
    stream = list(to_messages(load_sample(), "car-7", fault))[::10][:120]

    results = client.post("/predict/batch", json=stream).json()

    assert results[0]["sensor_alarm"] is False
    assert results[-1]["sensor_alarm"] is True
    assert results[-1]["model_used"] == FALLBACK_MODEL
    assert results[-1]["suspect_sensor"] == "stator_tooth"


def test_latest_and_reset(client, messages):
    assert client.get("/vehicles/car-1/latest").status_code == 404
    client.post("/predict", json=messages[0])
    client.post("/predict", json=messages[1])

    latest = client.get("/vehicles/car-1/latest")
    assert latest.status_code == 200
    assert latest.json()["t_s"] == messages[1]["t_s"]

    assert client.delete("/vehicles/car-1").status_code == 200
    assert client.get("/vehicles/car-1/latest").status_code == 404
    assert client.delete("/vehicles/car-1").status_code == 404
    # После сброса сессия начинается заново.
    assert client.post("/predict", json=messages[5]).json()["elapsed_s"] == 0.0


def test_websocket_receives_estimates(client, messages):
    with client.websocket_connect("/ws/car-1") as websocket:
        client.post("/predict", json=messages[0])
        client.post("/predict", json={**messages[1], "vehicle_id": "car-2"})
        client.post("/predict", json=messages[1])

        first = websocket.receive_json()
        second = websocket.receive_json()

    # Приходят только оценки своего автомобиля, по порядку.
    assert first["t_s"] == messages[0]["t_s"]
    assert second["t_s"] == messages[1]["t_s"]
    assert second["vehicle_id"] == "car-1"


def test_openapi_schema_describes_fields(client):
    schema = client.get("/openapi.json").json()

    sample = schema["components"]["schemas"]["Sample"]["properties"]
    assert "Модуль тока" in sample["i_s"]["description"]
    assert "/predict" in schema["paths"]


def test_repeated_sample_with_session_id_gives_conflict(client, messages):
    first = {**messages[0], "session_id": "run-1"}
    second = {**messages[1], "session_id": "run-1"}
    assert client.post("/predict", json=first).status_code == 200
    assert client.post("/predict", json=second).status_code == 200

    repeated = client.post("/predict", json=first)

    assert repeated.status_code == 409
    # Пакетный запрос повторы молча пропускает.
    batch = client.post(
        "/predict/batch", json=[first, second, {**messages[2], "session_id": "run-1"}]
    )
    assert [item["t_s"] for item in batch.json()] == [messages[2]["t_s"]]


def test_repeated_sample_without_session_id_gives_conflict(client, messages):
    assert client.post("/predict", json=messages[0]).status_code == 200

    repeated = client.post("/predict", json=messages[0])

    assert repeated.status_code == 409
    assert "не позже последнего" in repeated.json()["detail"]


def test_vehicles_list(client, messages):
    assert client.get("/vehicles").json() == []
    client.post("/predict", json={**messages[0], "vehicle_id": "car-b"})
    client.post("/predict", json=messages[0])

    listed = client.get("/vehicles").json()
    assert [item["vehicle_id"] for item in listed] == ["car-1", "car-b"]
    assert listed[0]["description"] is None

    client.delete("/vehicles/car-b")
    assert [item["vehicle_id"] for item in client.get("/vehicles").json()] == ["car-1"]


def test_vehicle_description_in_list(client, messages):
    client.post(
        "/predict", json={**messages[0], "description": "Стендовая запись, датчики исправны"}
    )

    info = client.get("/vehicles").json()[0]

    assert info["description"] == "Стендовая запись, датчики исправны"
    assert info["last_t_s"] == messages[0]["t_s"]
    too_long = client.post("/predict", json={**messages[1], "description": "x" * 301})
    assert too_long.status_code == 422


def test_relay_skips_broken_messages():
    """Испорченное сообщение из Redis пропускается и не останавливает пересылку."""
    from types import SimpleNamespace

    from api.main import Broadcaster, _relay_message

    app = SimpleNamespace(state=SimpleNamespace(latest={}, broadcaster=Broadcaster()))

    _relay_message(app, "not json")
    _relay_message(app, '{"t_s": 1}')
    _relay_message(app, '{"vehicle_id": "car-1", "t_s": 2}')

    assert app.state.latest == {"car-1": {"vehicle_id": "car-1", "t_s": 2}}
