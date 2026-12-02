-- Журнал прогнозов: результат потоковой обработки и основа мониторинга.

CREATE SCHEMA IF NOT EXISTS serving;

CREATE TABLE IF NOT EXISTS serving.predictions (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    vehicle_id       TEXT NOT NULL,
    session_id       TEXT NOT NULL DEFAULT '',
    t_s              DOUBLE PRECISION NOT NULL,
    rotor_estimate   DOUBLE PRECISION NOT NULL,
    model_used       TEXT NOT NULL,
    low_confidence   BOOLEAN NOT NULL,
    sensor_alarm     BOOLEAN NOT NULL,
    suspect_sensor   TEXT,
    reference_pm     DOUBLE PRECISION,   -- измеренная температура ротора, если известна
    sensors          JSONB NOT NULL,     -- показание, прогноз и расхождение по каждому датчику
    kafka_partition  INTEGER,
    kafka_offset     BIGINT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Один отсчет записывается один раз: повторная доставка сообщения
    -- из Kafka не создает дубликат.
    UNIQUE (vehicle_id, session_id, t_s)
);

CREATE INDEX IF NOT EXISTS predictions_vehicle_time_idx
    ON serving.predictions (vehicle_id, session_id, t_s DESC);

-- Мониторинг качества: ошибка оценки там, где известна измеренная температура,
-- доля отсчетов с пониженной точностью и со сработавшей проверкой датчика.
CREATE OR REPLACE VIEW serving.quality_by_session AS
SELECT
    vehicle_id,
    session_id,
    count(*)                                          AS samples,
    min(created_at)                                   AS started_at,
    max(t_s) - min(t_s)                               AS duration_s,
    avg(abs(rotor_estimate - reference_pm))           AS mae,
    percentile_cont(0.95) WITHIN GROUP (
        ORDER BY abs(rotor_estimate - reference_pm))  AS p95,
    avg(rotor_estimate - reference_pm)                AS bias,
    avg(low_confidence::int)                          AS low_confidence_share,
    avg(sensor_alarm::int)                            AS sensor_alarm_share,
    avg((model_used = 'rotor_pm_fallback')::int)      AS fallback_share
FROM serving.predictions
GROUP BY vehicle_id, session_id;
