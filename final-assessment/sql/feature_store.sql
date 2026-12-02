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

-- Справочник классов нагревостойкости изоляции, собранный с веб-страницы.
CREATE TABLE IF NOT EXISTS feature_store.insulation_classes (
    thermal_class   INTEGER PRIMARY KEY,          -- обозначение класса по IEC 60085
    letter          TEXT,                         -- прежнее буквенное обозначение
    max_hot_spot_c  DOUBLE PRECISION NOT NULL,    -- предельная температура в самой горячей точке
    materials       TEXT,
    source_url      TEXT NOT NULL,
    scraped_at      TIMESTAMPTZ NOT NULL DEFAULT now()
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
    -- признак с обогащением из справочника классов изоляции
    winding_margin_c         DOUBLE PRECISION,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (entity_id, event_time_s)
);

-- Заполняет историю признаков для одной сессии.
-- p_step_s            шаг сетки времени в секундах
-- p_insulation_class  класс изоляции, относительно которого считается запас
-- Возвращает число записанных строк. Повторный вызов заменяет прежние строки.
CREATE OR REPLACE FUNCTION feature_store.backfill_session(
    p_profile_id        INTEGER,
    p_step_s            DOUBLE PRECISION DEFAULT 10,
    p_insulation_class  INTEGER DEFAULT 155
)
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_entity  TEXT := 'session-' || p_profile_id;
    v_limit   DOUBLE PRECISION;
    v_rows    INTEGER;
BEGIN
    SELECT max_hot_spot_c INTO v_limit
    FROM feature_store.insulation_classes
    WHERE thermal_class = p_insulation_class;

    DELETE FROM feature_store.thermal_state WHERE entity_id = v_entity;

    INSERT INTO feature_store.thermal_state (
        entity_id, event_time_s,
        coolant, ambient, coolant_ewma_1200s, i_s_sq_ewma_300s, i_s_sq_ewma_1200s,
        speed_sq_ewma_1200s, u_s_ewma_1200s, mech_power_kw_ewma_300s,
        load_avg_300s, winding_rate_c_per_min, winding_margin_c
    )
    SELECT
        v_entity, t_s,
        coolant, ambient, coolant_ewma_1200s, i_s_sq_ewma_300s, i_s_sq_ewma_1200s,
        speed_sq_ewma_1200s, u_s_ewma_1200s, mech_power_kw_ewma_300s,
        load_avg_300s,
        -- скорость изменения температуры обмотки за последнюю минуту
        coalesce((stator_winding - winding_before) / nullif((t_s - time_before) / 60.0, 0), 0),
        v_limit - stator_winding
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
    p_insulation_class  INTEGER DEFAULT 155
)
RETURNS TABLE (profile_id INTEGER, rows_written INTEGER)
LANGUAGE plpgsql
AS $$
BEGIN
    FOR profile_id IN
        SELECT DISTINCT f.profile_id FROM features.motor_features AS f ORDER BY 1
    LOOP
        rows_written := feature_store.backfill_session(profile_id, p_step_s, p_insulation_class);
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
CREATE OR REPLACE VIEW feature_store.latest AS
SELECT DISTINCT ON (entity_id) *
FROM feature_store.thermal_state
ORDER BY entity_id, event_time_s DESC;
