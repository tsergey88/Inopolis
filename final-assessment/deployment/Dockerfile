# Общий образ для API, обработчика потока и имитатора автомобиля.
# Какой сервис запускается, определяет команда в docker-compose.yml.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Зависимости ставятся отдельным слоем: он пересобирается только при их изменении.
# Если в deployment/wheels лежат заранее скачанные пакеты (команда make wheels),
# установка идет из них без обращения к сети. Это нужно там, где из контейнеров
# нет доступа к PyPI. Иначе пакеты скачиваются как обычно.
# Папка deployment подключается только на время установки и в образ не попадает.
RUN --mount=type=bind,source=deployment,target=/tmp/deployment \
    if ls /tmp/deployment/wheels/*.whl > /dev/null 2>&1; then \
        pip install --no-cache-dir --no-index --find-links /tmp/deployment/wheels \
            -r /tmp/deployment/requirements-runtime.txt; \
    else \
        pip install --no-cache-dir -r /tmp/deployment/requirements-runtime.txt; \
    fi

COPY src ./src
COPY api ./api
COPY streaming ./streaming
COPY sql ./sql
COPY models ./models
COPY data/samples ./data/samples

# Сервисы работают от имени обычного пользователя.
RUN useradd --create-home app
USER app

EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
