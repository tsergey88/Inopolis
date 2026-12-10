-- Хранилище признаков: локальная (offline) часть в PostgreSQL.
--
-- Сущность хранилища это сессия записи (в рабочей системе: автомобиль).
-- Для каждой сущности хранится история значений признаков по времени.
-- Из этой истории берутся обучающие выборки и значения "на момент времени",
-- а последние значения переносятся в оперативное (online) хранилище в Redis.

CREATE SCHEMA IF NOT EXISTS feature_store;

-- Реестр признаков: что хранится, в каких единицах и откуда берется.
CREATE TABLE IF NOT EXISTS feature_store.feature_registry (
    name           TEXT PRIMARY KEY,
    description    TEXT NOT NULL,
    unit           TEXT NOT NULL,
    source         TEXT NOT NULL,      -- как получен признак
    used_by_model  BOOLEAN NOT NULL,   -- входит ли в финальную модель ротора
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Таблица прежней версии хранилища, удаляется при обновлении существующей базы.
DROP TABLE IF EXISTS feature_store.insulation_classes;

-- Свойства марок неодимовых магнитов из каталогов производителей.
-- Заполняется скриптом src/feature_store/magnets.py.
CREATE TABLE IF NOT EXISTS feature_store.magnet_grades (
    source              TEXT NOT NULL,              -- производитель
    source_url          TEXT NOT NULL,
    grade               TEXT NOT NULL,              -- марка по каталогу производителя
    br_t                DOUBLE PRECISION,           -- остаточная индукция при 20 °C, Тл
    hcj_ka_m            DOUBLE PRECISION,           -- коэрцитивная сила по намагниченности, кА/м
    alpha_br_pct_per_c  DOUBLE PRECISION NOT NULL,  -- температурный коэффициент индукции, %/°C
    tmax_c              DOUBLE PRECISION NOT NULL,  -- предельная рабочая температура, °C
    scraped_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, grade)
);

-- Сводка по температурным классам после сверки двух источников.
CREATE TABLE IF NOT EXISTS feature_store.magnet_series (
    series              TEXT PRIMARY KEY,           -- N, M, H, SH, UH, EH, AH
    nominal_tmax_c      DOUBLE PRECISION NOT NULL,  -- предел класса по общепринятой схеме
    tmax_c              DOUBLE PRECISION NOT NULL,  -- наименьший предел по источникам
    alpha_br_pct_per_c  DOUBLE PRECISION NOT NULL,  -- средний коэффициент по источникам
    sources             INTEGER NOT NULL,           -- сколько источников подтверждают класс
    grades              INTEGER NOT NULL            -- сколько марок попало в класс
);

-- История значений признаков.
CREATE TABLE IF NOT EXISTS feature_store.thermal_state (
    entity_id                TEXT NOT NULL,
    event_time_s             DOUBLE PRECISION NOT NULL,
    -- признаки из слоя features
    coolant                  DOUBLE PRECISION NOT NULL,
    ambient                  DOUBLE PRECISION NOT NULL,
    coolant_ewma_1200s       DOUBLE PRECISION NOT NULL,
    i_s_sq_ewma_300s         DOUBLE PRECISION NOT NULL,
    i_s_sq_ewma_1200s        DOUBLE PRECISION NOT NULL,
    speed_sq_ewma_1200s      DOUBLE PRECISION NOT NULL,
    u_s_ewma_1200s           DOUBLE PRECISION NOT NULL,
    mech_power_kw_ewma_300s  DOUBLE PRECISION NOT NULL,
    -- признаки, вычисляемые в SQL оконными функциями
    load_avg_300s            DOUBLE PRECISION NOT NULL,
    winding_rate_c_per_min   DOUBLE PRECISION NOT NULL,
    -- запас обмотки до предела класса изоляции по IEC 60085
    winding_margin_c         DOUBLE PRECISION,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (entity_id, event_time_s)
);

-- Показатели магнитов по каталогам производителей. Считаются по измеренной
-- на стенде температуре ротора, поэтому в модель не входят: это ее цель.
-- В сервисе те же показатели считаются по оценке модели.
ALTER TABLE feature_store.thermal_state
    ADD COLUMN IF NOT EXISTS magnet_margin_c DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS remanence_loss_pct DOUBLE PRECISION;

-- Прежние версии функций с другими параметрами.
DROP FUNCTION IF EXISTS feature_store.backfill_all(DOUBLE PRECISION, INTEGER);
DROP FUNCTION IF EXISTS feature_store.backfill_session(INTEGER, DOUBLE PRECISION, INTEGER);

-- Заполняет историю признаков для одной сессии.
-- p_step_s             шаг сетки времени в секундах
-- p_insulation_limit   предельная температура изоляции обмотки, °C. По IEC 60085
--                      номер класса изоляции и есть его предельная температура:
--                      класс 155 означает 155 °C.
-- p_magnet_series      температурный класс магнитов из feature_store.magnet_series
-- Возвращает число записанных строк. Повторный вызов заменяет прежние строки.
CREATE OR REPLACE FUNCTION feature_store.backfill_session(
    p_profile_id        INTEGER,
    p_step_s            DOUBLE PRECISION DEFAULT 10,
    p_insulation_limit  DOUBLE PRECISION DEFAULT 155,
    p_magnet_series     TEXT DEFAULT NULL
)
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_entity        TEXT := 'session-' || p_profile_id;
    v_magnet_tmax   DOUBLE PRECISION;
    v_magnet_alpha  DOUBLE PRECISION;
    v_rows          INTEGER;
BEGIN
    SELECT tmax_c, alpha_br_pct_per_c INTO v_magnet_tmax, v_magnet_alpha
    FROM feature_store.magnet_series
    WHERE series = p_magnet_series;
    IF p_magnet_series IS NOT NULL AND NOT FOUND THEN
        RAISE EXCEPTION 'Класс магнитов % не найден в feature_store.magnet_series', p_magnet_series;
    END IF;

    DELETE FROM feature_store.thermal_state WHERE entity_id = v_entity;

    INSERT INTO feature_store.thermal_state (
        entity_id, event_time_s,
        coolant, ambient, coolant_ewma_1200s, i_s_sq_ewma_300s, i_s_sq_ewma_1200s,
        speed_sq_ewma_1200s, u_s_ewma_1200s, mech_power_kw_ewma_300s,
        load_avg_300s, winding_rate_c_per_min, winding_margin_c,
        magnet_margin_c, remanence_loss_pct
    )
    SELECT
        v_entity, t_s,
        coolant, ambient, coolant_ewma_1200s, i_s_sq_ewma_300s, i_s_sq_ewma_1200s,
        speed_sq_ewma_1200s, u_s_ewma_1200s, mech_power_kw_ewma_300s,
        load_avg_300s,
        -- скорость изменения температуры обмотки за последнюю минуту
        coalesce((stator_winding - winding_before) / nullif((t_s - time_before) / 60.0, 0), 0),
        p_insulation_limit - stator_winding,
        v_magnet_tmax - pm,
        -- потеря остаточной индукции относительно 20 °C, %
        -v_magnet_alpha * (pm - 20)
    FROM (
        SELECT
            f.*,
            -- средняя механическая мощность за последние 5 минут
            avg(f.mech_power_kw) OVER five_minutes               AS load_avg_300s,
            first_value(f.stator_winding) OVER one_minute        AS winding_before,
            first_value(f.t_s) OVER one_minute                   AS time_before
        FROM features.motor_features AS f
        WHERE f.profile_id = p_profile_id
        WINDOW
            five_minutes AS (ORDER BY f.t_s RANGE BETWEEN 300 PRECEDING AND CURRENT ROW),
            one_minute   AS (ORDER BY f.t_s RANGE BETWEEN 60 PRECEDING AND CURRENT ROW)
    ) AS windowed
    -- окна считаются по всем отсчетам, в историю попадает сетка с шагом p_step_s
    WHERE abs(t_s / p_step_s - round(t_s / p_step_s)) < 1e-9;

    GET DIAGNOSTICS v_rows = ROW_COUNT;
    RETURN v_rows;
END;
$$;

-- Заполняет историю для всех сессий слоя features.
CREATE OR REPLACE FUNCTION feature_store.backfill_all(
    p_step_s            DOUBLE PRECISION DEFAULT 10,
    p_insulation_limit  DOUBLE PRECISION DEFAULT 155,
    p_magnet_series     TEXT DEFAULT NULL
)
RETURNS TABLE (profile_id INTEGER, rows_written INTEGER)
LANGUAGE plpgsql
AS $$
BEGIN
    FOR profile_id IN
        SELECT DISTINCT f.profile_id FROM features.motor_features AS f ORDER BY 1
    LOOP
        rows_written := feature_store.backfill_session(
            profile_id, p_step_s, p_insulation_limit, p_magnet_series
        );
        RETURN NEXT;
    END LOOP;
END;
$$;

-- Значения признаков сущности на заданный момент времени: последняя запись
-- не позже этого момента. Так собирается обучающая выборка без заглядывания
-- в будущее.
CREATE OR REPLACE FUNCTION feature_store.get_as_of(
    p_entity_id  TEXT,
    p_time_s     DOUBLE PRECISION
)
RETURNS SETOF feature_store.thermal_state
LANGUAGE sql STABLE
AS $$
    SELECT *
    FROM feature_store.thermal_state
    WHERE entity_id = p_entity_id AND event_time_s <= p_time_s
    ORDER BY event_time_s DESC
    LIMIT 1
$$;

-- Последние значения по каждой сущности: источник для оперативного хранилища.
-- Представление пересоздается, потому что набор столбцов истории мог измениться.
DROP VIEW IF EXISTS feature_store.latest;
CREATE VIEW feature_store.latest AS
SELECT DISTINCT ON (entity_id) *
FROM feature_store.thermal_state
ORDER BY entity_id, event_time_s DESC;
