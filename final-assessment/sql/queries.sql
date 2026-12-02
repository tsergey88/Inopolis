-- Запросы для проверки слоев и разведочного анализа.

-- Число строк в каждом слое.
SELECT 'raw' AS layer, count(*) FROM raw.measurements
UNION ALL SELECT 'cleaned', count(*) FROM cleaned.measurements
UNION ALL SELECT 'enriched', count(*) FROM enriched.measurements
UNION ALL SELECT 'features', count(*) FROM features.motor_features;

-- Что исправила очистка, по сессиям с наибольшим числом правок.
SELECT *
FROM cleaned.cleaning_log
ORDER BY out_of_range + spikes + interpolated + rows_dropped DESC
LIMIT 20;

-- Самые длинные и самые горячие сессии.
SELECT profile_id, n_rows, round((duration_s / 3600)::numeric, 2) AS hours,
       round(pm_max::numeric, 1) AS pm_max
FROM enriched.sessions
ORDER BY pm_max DESC;

-- Распределение температуры ротора по интервалам в 10 градусов.
SELECT floor(pm / 10) * 10 AS pm_from, count(*) AS n
FROM cleaned.measurements
GROUP BY 1
ORDER BY 1;

-- Разрывы по времени внутри сессий после очистки.
SELECT profile_id, step, step - lag(step) OVER w AS gap_steps
FROM cleaned.measurements
WINDOW w AS (PARTITION BY profile_id ORDER BY step)
ORDER BY gap_steps DESC NULLS LAST
LIMIT 20;
