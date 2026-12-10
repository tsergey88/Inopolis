"""REST API и WebSocket сервиса оценки температуры ротора.

Запуск:
    uvicorn api.main:app --port 8000

Переменные окружения:
    REDIS_URL - адрес Redis. Если задан, состояние автомобилей хранится в Redis,
                а в WebSocket попадают и прогнозы обработчика потока Kafka.
                Если не задан, состояние живет в памяти процесса.

Документация по адресу /docs создается автоматически из описаний ниже.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager, suppress
from typing import Any

import redis
import redis.asyncio as aioredis
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from src.config import get_redis_url
from src.serving.engine import Engine
from src.serving.schemas import Estimate, Sample, VehicleInfo
from src.serving.state import InferenceService, InMemoryStateStore, RedisStateStore
from streaming.config import PREDICTIONS_CHANNEL

logger = logging.getLogger(__name__)

# Пауза перед повторной подпиской на прогнозы после обрыва связи с Redis, с.
RELAY_RETRY_S = 2.0
# Наибольшее число отсчетов в пакетном запросе: 2000 отсчетов это около 17 минут
# записи. Ограничение не дает одному запросу надолго занять цикл событий.
MAX_BATCH = 2000
# Сколько прогнозов может ждать отправки одному клиенту WebSocket. Если клиент
# не успевает их забирать, самые старые отбрасываются.
CLIENT_QUEUE_SIZE = 1000


class Broadcaster:
    """Раздает прогнозы подключенным по WebSocket клиентам."""

    def __init__(self) -> None:
        self._queues: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, vehicle_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE_SIZE)
        self._queues.setdefault(vehicle_id, set()).add(queue)
        return queue

    def unsubscribe(self, vehicle_id: str, queue: asyncio.Queue) -> None:
        listeners = self._queues.get(vehicle_id, set())
        listeners.discard(queue)
        if not listeners:
            self._queues.pop(vehicle_id, None)

    def publish(self, vehicle_id: str, message: dict[str, Any]) -> None:
        for queue in self._queues.get(vehicle_id, ()):
            # Медленный клиент не должен тормозить остальных: при переполнении
            # очереди самое старое сообщение отбрасывается.
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            queue.put_nowait(message)


class ModelInfo(BaseModel):
    """Описание загруженной модели из карточки моделей."""

    name: str
    title: str
    target: str
    algorithm: str
    n_features: int
    test_mae: float = Field(description="Средняя абсолютная ошибка на тестовых сессиях, °C")
    alarm_threshold_c: float | None = Field(
        default=None, description="Порог срабатывания для моделей проверки датчиков"
    )


class Health(BaseModel):
    """Состояние сервиса: загруженные модели и вид хранилища состояния."""

    status: str
    models: list[str]
    state_store: str


async def _relay_from_redis(app: FastAPI, redis_url: str) -> None:
    """Пересылает прогнозы обработчика потока из Redis клиентам WebSocket."""
    # При обрыве связи с Redis подписка восстанавливается после паузы,
    # иначе клиенты WebSocket молча перестали бы получать прогнозы.
    while True:
        client = aioredis.from_url(redis_url, decode_responses=True)
        pubsub = client.pubsub()
        try:
            await pubsub.psubscribe(PREDICTIONS_CHANNEL + "*")
            async for message in pubsub.listen():
                if message["type"] == "pmessage":
                    _relay_message(app, message["data"])
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.warning("Связь с Redis потеряна (%s), повтор через %s с", error, RELAY_RETRY_S)
        finally:
            await pubsub.aclose()
            await client.aclose()
        await asyncio.sleep(RELAY_RETRY_S)


def _relay_message(app: FastAPI, data: str) -> None:
    """Передает один прогноз клиентам. Испорченное сообщение пропускается."""
    try:
        payload = json.loads(data)
        vehicle_id = payload["vehicle_id"]
    except (ValueError, KeyError, TypeError):
        logger.warning("Пропущено некорректное сообщение из Redis")
        return
    app.state.latest[vehicle_id] = payload
    app.state.broadcaster.publish(vehicle_id, payload)


def create_app(service: InferenceService | None = None, redis_url: str | None = None) -> FastAPI:
    """Создает приложение. В тестах сюда передается готовый сервис без Redis."""
    redis_url = redis_url if redis_url is not None else get_redis_url()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        relay = None
        if service is not None:
            app.state.service = service
            app.state.store_name = "memory"
        elif redis_url:
            store = RedisStateStore(redis.Redis.from_url(redis_url, decode_responses=True))
            app.state.service = InferenceService(Engine.load(), store)
            app.state.store_name = "redis"
            relay = asyncio.create_task(_relay_from_redis(app, redis_url))
        else:
            app.state.service = InferenceService(Engine.load(), InMemoryStateStore())
            app.state.store_name = "memory"
        app.state.broadcaster = Broadcaster()
        app.state.latest = {}
        yield
        if relay is not None:
            relay.cancel()
            with suppress(asyncio.CancelledError):
                await relay

    app = FastAPI(
        title="Виртуальный датчик температуры ротора",
        description=(
            "Оценивает температуру ротора тягового электродвигателя по сигналам из шины CAN "
            "и проверяет правдоподобие показаний датчиков температуры статора."
        ),
        version="1.0.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def remember(result: dict[str, Any]) -> None:
        app.state.latest[result["vehicle_id"]] = result
        app.state.broadcaster.publish(result["vehicle_id"], result)

    # Обработчики асинхронные: они выполняются в основном цикле событий, поэтому
    # могут безопасно класть сообщения в очереди WebSocket. Сама обработка
    # отсчета занимает доли миллисекунды и цикл не задерживает.

    @app.get("/health", response_model=Health, summary="Состояние сервиса")
    async def health() -> Health:
        engine = app.state.service.engine
        return Health(status="ok", models=sorted(engine.models), state_store=app.state.store_name)

    @app.get("/models", response_model=list[ModelInfo], summary="Загруженные модели")
    async def models() -> list[ModelInfo]:
        card = app.state.service.engine.card
        return [
            ModelInfo(
                name=name,
                title=entry["title"],
                target=entry["target"],
                algorithm=entry["algorithm"],
                n_features=len(entry["features"]),
                test_mae=entry["test_metrics"]["mae"],
                alarm_threshold_c=entry.get("sensor_check", {}).get("alarm_threshold_c"),
            )
            for name, entry in card["models"].items()
        ]

    @app.post("/predict", response_model=Estimate, summary="Оценка по одному отсчету")
    async def predict(sample: Sample) -> dict[str, Any]:
        """Оценка температуры ротора и состояние датчиков статора по одному отсчету.

        Сервис помнит предысторию автомобиля, поэтому отсчеты одного автомобиля
        нужно присылать по порядку. Повторный отсчет отклоняется с кодом 409.
        """
        result = app.state.service.handle(sample.model_dump())
        if result is None:
            raise HTTPException(
                status_code=409,
                detail="Время отсчета не позже последнего обработанного в этой сессии",
            )
        remember(result)
        return result

    @app.post("/predict/batch", response_model=list[Estimate], summary="Оценка по набору отсчетов")
    async def predict_batch(samples: list[Sample]) -> list[dict[str, Any]]:
        """Обрабатывает отсчеты в порядке их следования в запросе."""
        if not samples:
            raise HTTPException(status_code=422, detail="Список отсчетов пуст")
        if len(samples) > MAX_BATCH:
            raise HTTPException(
                status_code=422, detail=f"Слишком много отсчетов: не более {MAX_BATCH} за запрос"
            )
        results = [app.state.service.handle(sample.model_dump()) for sample in samples]
        # Повторно доставленные отсчеты пропускаются и в ответ не попадают.
        results = [result for result in results if result is not None]
        for result in results:
            remember(result)
        return results

    @app.get("/vehicles", response_model=list[VehicleInfo], summary="Известные автомобили")
    async def vehicles() -> list[dict[str, Any]]:
        """Автомобили, от которых сервис получал данные, с описанием.

        В список попадают и автомобили, обработанные потоком из Kafka.
        """
        return app.state.service.vehicles()

    @app.get(
        "/vehicles/{vehicle_id}/latest",
        response_model=Estimate,
        summary="Последняя оценка для автомобиля",
    )
    async def latest(vehicle_id: str) -> dict[str, Any]:
        """Последний ответ по автомобилю: от API или от обработчика потока."""
        if vehicle_id not in app.state.latest:
            raise HTTPException(status_code=404, detail="Для этого автомобиля оценок еще нет")
        return app.state.latest[vehicle_id]

    @app.delete("/vehicles/{vehicle_id}", summary="Сбросить состояние автомобиля")
    async def reset(vehicle_id: str) -> dict[str, Any]:
        """Забывает предысторию автомобиля. Следующий отсчет начнет новую сессию."""
        existed = app.state.service.reset(vehicle_id)
        app.state.latest.pop(vehicle_id, None)
        if not existed:
            raise HTTPException(status_code=404, detail="Автомобиль не найден")
        return {"vehicle_id": vehicle_id, "reset": True}

    @app.websocket("/ws/{vehicle_id}")
    async def stream(websocket: WebSocket, vehicle_id: str) -> None:
        """Поток оценок для одного автомобиля в реальном времени."""
        await websocket.accept()
        queue = app.state.broadcaster.subscribe(vehicle_id)
        # Клиент ничего не присылает, но чтение нужно, чтобы заметить отключение.
        receiver = asyncio.create_task(websocket.receive_text())
        try:
            while True:
                getter = asyncio.create_task(queue.get())
                done, _ = await asyncio.wait(
                    {receiver, getter}, return_when=asyncio.FIRST_COMPLETED
                )
                if getter in done:
                    await websocket.send_json(getter.result())
                else:
                    getter.cancel()
                if receiver in done:
                    if receiver.exception() is not None:
                        break
                    receiver = asyncio.create_task(websocket.receive_text())
        except WebSocketDisconnect:
            pass
        finally:
            receiver.cancel()
            app.state.broadcaster.unsubscribe(vehicle_id, queue)

    return app


app = create_app()
