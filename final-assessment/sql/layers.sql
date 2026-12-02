-- Преобразование cleaned -> enriched.
-- Формулы совпадают с функцией derived_signals в src/features/build.py,
-- совпадение проверяется интеграционным тестом.

TRUNCATE enriched.measurements;

INSERT INTO enriched.measurements (
    row_id, profile_id, step, t_s,
    u_q, coolant, stator_winding, u_d, stator_tooth, motor_speed,
    i_d, i_q, pm, stator_yoke, ambient, torque,
    i_s, u_s, i_s_sq, speed_abs, speed_sq, mech_power_kw
)
SELECT
    row_id, profile_id, step, t_s,
    u_q, coolant, stator_winding, u_d, stator_tooth, motor_speed,
    i_d, i_q, pm, stator_yoke, ambient, torque,
    sqrt(i_d * i_d + i_q * i_q)             AS i_s,
    sqrt(u_d * u_d + u_q * u_q)             AS u_s,
    i_d * i_d + i_q * i_q                   AS i_s_sq,
    abs(motor_speed)                        AS speed_abs,
    power(motor_speed / 1000.0, 2)          AS speed_sq,
    -- момент [Н*м] * угловая скорость [рад/с] / 1000
    torque * motor_speed * pi() / 30000.0   AS mech_power_kw
FROM cleaned.measurements;

-- Сводка по сессиям.
TRUNCATE enriched.sessions;

INSERT INTO enriched.sessions (
    profile_id, n_rows, duration_s,
    pm_min, pm_max, pm_mean, stator_winding_max,
    coolant_mean, ambient_mean, speed_abs_mean, i_s_mean, mech_power_kw_max
)
SELECT
    profile_id,
    count(*),
    max(t_s) - min(t_s),
    min(pm), max(pm), avg(pm),
    max(stator_winding),
    avg(coolant), avg(ambient), avg(speed_abs), avg(i_s),
    max(mech_power_kw)
FROM enriched.measurements
GROUP BY profile_id;
