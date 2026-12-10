# Короткие команды для типовых действий.

PYTHON ?= python
CSV ?= data/raw/measures_v2.csv

.PHONY: up down demo wheels frontend-build docs download etl features train test test-unit ddl

# Запустить сервисы
up:
	docker compose up -d --wait

# Запустить сервисы вместе с имитатором автомобиля
demo:
	docker compose --profile demo up -d --build

# Скачать пакеты для сборки образа без доступа к PyPI из контейнера.
# ARCH: aarch64 для Apple Silicon, x86_64 для остальных.
ARCH ?= $(shell uname -m | sed 's/arm64/aarch64/')
wheels:
	$(PYTHON) -m pip download -r deployment/requirements-runtime.txt -r deployment/requirements-pipeline.txt -d deployment/wheels \
		--only-binary=:all: --python-version 3.13 --implementation cp \
		--platform manylinux2014_$(ARCH) --platform manylinux_2_17_$(ARCH) \
		--platform manylinux_2_27_$(ARCH) --platform manylinux_2_28_$(ARCH)

# Собрать веб-интерфейс на компьютере (нужен Node.js). Требуется только там,
# где из контейнеров нет доступа к реестру npm.
frontend-build:
	cd frontend && npm ci --no-audit --no-fund && npm run build

# Остановить сервисы
down:
	docker compose down

# Скачать датасет с Kaggle в data/raw
download:
	$(PYTHON) -m src.data.download

# Полный ETL: файл -> raw -> cleaned -> enriched -> features
etl:
	$(PYTHON) -m src.etl_pipeline --csv $(CSV)

# Собрать диаграмму архитектуры и отчет в папке docs.
# Презентация собирается отдельно из шаблона курса: docs/src/build_presentation_pptx.py
docs:
	$(PYTHON) docs/src/build_architecture.py
	$(PYTHON) docs/src/build_report.py

# Обновить хранилище признаков: каталоги магнитов, история в PostgreSQL, последние значения в Redis
features:
	$(PYTHON) -m src.feature_store.materialize

# Обучить и выгрузить финальные модели в папку models
train:
	$(PYTHON) -m src.models.train

# Все тесты с измерением покрытия кода в src, api и streaming.
# Интеграционным тестам нужны запущенные PostgreSQL, Kafka и Redis (make up).
test:
	$(PYTHON) -m pytest --cov --cov-report=term-missing

# Только unit-тесты
test-unit:
	$(PYTHON) -m pytest tests/unit

# Пересоздать SQL-описание слоя признаков из кода
ddl:
	$(PYTHON) -m src.features.build > sql/features_layer.sql
