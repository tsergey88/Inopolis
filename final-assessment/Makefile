# Короткие команды для типовых действий.

PYTHON ?= python
CSV ?= data/raw/measures_v2.csv

.PHONY: up down download etl test test-unit ddl

# Запустить сервисы
up:
	docker compose up -d --wait

# Остановить сервисы
down:
	docker compose down

# Скачать датасет с Kaggle в data/raw
download:
	$(PYTHON) -m src.data.download

# Полный ETL: файл -> raw -> cleaned -> enriched -> features
etl:
	$(PYTHON) -m src.etl_pipeline --csv $(CSV)

# Все тесты с измерением покрытия (интеграционным нужен запущенный PostgreSQL)
test:
	$(PYTHON) -m pytest --cov=src --cov-report=term-missing

# Только unit-тесты
test-unit:
	$(PYTHON) -m pytest tests/unit

# Пересоздать SQL-описание слоя признаков из кода
ddl:
	$(PYTHON) -m src.features.build > sql/features_layer.sql
