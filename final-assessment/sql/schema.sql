-- Логические слои данных в PostgreSQL.
-- raw      - исходные данные как в файле
-- cleaned  - очищенные данные с осью времени
-- enriched - очищенные данные с вычисляемыми физическими величинами
-- features - готовые признаки для обучения (таблица описана в features_layer.sql)

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS cleaned;
CREATE SCHEMA IF NOT EXISTS enriched;
CREATE SCHEMA IF NOT EXISTS features;

-- Raw: строки файла measures_v2.csv без изменений.
-- row_id сохраняет порядок строк файла: по нему восстанавливается время внутри сессии.
CREATE TABLE IF NOT EXISTS raw.measurements (
    row_id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    u_q             DOUBLE PRECISION,
    coolant         DOUBLE PRECISION,
    stator_winding  DOUBLE PRECISION,
    u_d             DOUBLE PRECISION,
    stator_tooth    DOUBLE PRECISION,
    motor_speed     DOUBLE PRECISION,
    i_d             DOUBLE PRECISION,
    i_q             DOUBLE PRECISION,
    pm              DOUBLE PRECISION,
    stator_yoke     DOUBLE PRECISION,
    ambient         DOUBLE PRECISION,
    torque          DOUBLE PRECISION,
    profile_id      INTEGER,
    loaded_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS raw_measurements_profile_idx
    ON raw.measurements (profile_id, row_id);

-- Cleaned: без дубликатов, выбросов и пропусков.
-- step - номер отсчета внутри сессии, t_s - время от начала сессии в секундах.
CREATE TABLE IF NOT EXISTS cleaned.measurements (
    row_id          BIGINT PRIMARY KEY,
    profile_id      INTEGER NOT NULL,
    step            INTEGER NOT NULL,
    t_s             DOUBLE PRECISION NOT NULL,
    u_q             DOUBLE PRECISION NOT NULL,
    coolant         DOUBLE PRECISION NOT NULL,
    stator_winding  DOUBLE PRECISION NOT NULL,
    u_d             DOUBLE PRECISION NOT NULL,
    stator_tooth    DOUBLE PRECISION NOT NULL,
    motor_speed     DOUBLE PRECISION NOT NULL,
    i_d             DOUBLE PRECISION NOT NULL,
    i_q             DOUBLE PRECISION NOT NULL,
    pm              DOUBLE PRECISION NOT NULL,
    stator_yoke     DOUBLE PRECISION NOT NULL,
    ambient         DOUBLE PRECISION NOT NULL,
    torque          DOUBLE PRECISION NOT NULL,
    UNIQUE (profile_id, step)
);

-- Журнал очистки: что и сколько исправлено в каждой сессии.
CREATE TABLE IF NOT EXISTS cleaned.cleaning_log (
    profile_id          INTEGER PRIMARY KEY,
    rows_in             INTEGER NOT NULL,
    duplicates_removed  INTEGER NOT NULL,
    repeated_rows       INTEGER NOT NULL,
    out_of_range        INTEGER NOT NULL,
    spikes              INTEGER NOT NULL,
    interpolated        INTEGER NOT NULL,
    rows_dropped        INTEGER NOT NULL,
    rows_out            INTEGER NOT NULL,
    cleaned_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Заменяет исчезающе малое число нулем, чтобы умножение не вызывало ошибку
-- потери значимости (underflow).
CREATE OR REPLACE FUNCTION enriched.tiny_to_zero(x DOUBLE PRECISION)
RETURNS DOUBLE PRECISION
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT CASE WHEN abs(x) < 1e-100 THEN 0.0 ELSE x END $$;

-- Enriched: к очищенным сигналам добавлены вычисляемые величины.
CREATE TABLE IF NOT EXISTS enriched.measurements (
    row_id          BIGINT PRIMARY KEY,
    profile_id      INTEGER NOT NULL,
    step            INTEGER NOT NULL,
    t_s             DOUBLE PRECISION NOT NULL,
    u_q             DOUBLE PRECISION NOT NULL,
    coolant         DOUBLE PRECISION NOT NULL,
    stator_winding  DOUBLE PRECISION NOT NULL,
    u_d             DOUBLE PRECISION NOT NULL,
    stator_tooth    DOUBLE PRECISION NOT NULL,
    motor_speed     DOUBLE PRECISION NOT NULL,
    i_d             DOUBLE PRECISION NOT NULL,
    i_q             DOUBLE PRECISION NOT NULL,
    pm              DOUBLE PRECISION NOT NULL,
    stator_yoke     DOUBLE PRECISION NOT NULL,
    ambient         DOUBLE PRECISION NOT NULL,
    torque          DOUBLE PRECISION NOT NULL,
    i_s             DOUBLE PRECISION NOT NULL,  -- модуль тока, А
    u_s             DOUBLE PRECISION NOT NULL,  -- модуль напряжения, В
    i_s_sq          DOUBLE PRECISION NOT NULL,  -- квадрат тока: потери в меди
    speed_abs       DOUBLE PRECISION NOT NULL,  -- обороты по модулю, об/мин
    speed_sq        DOUBLE PRECISION NOT NULL,  -- квадрат оборотов в тыс. об/мин: потери в стали
    mech_power_kw   DOUBLE PRECISION NOT NULL,  -- механическая мощность на валу, кВт
    UNIQUE (profile_id, step)
);

-- Сводка по сессиям записи.
CREATE TABLE IF NOT EXISTS enriched.sessions (
    profile_id          INTEGER PRIMARY KEY,
    n_rows              INTEGER NOT NULL,
    duration_s          DOUBLE PRECISION NOT NULL,
    pm_min              DOUBLE PRECISION NOT NULL,
    pm_max              DOUBLE PRECISION NOT NULL,
    pm_mean             DOUBLE PRECISION NOT NULL,
    stator_winding_max  DOUBLE PRECISION NOT NULL,
    coolant_mean        DOUBLE PRECISION NOT NULL,
    ambient_mean        DOUBLE PRECISION NOT NULL,
    speed_abs_mean      DOUBLE PRECISION NOT NULL,
    i_s_mean            DOUBLE PRECISION NOT NULL,
    mech_power_kw_max   DOUBLE PRECISION NOT NULL
);
