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
    m.row_id, m.profile_id, m.step, m.t_s,
    m.u_q, m.coolant, m.stator_winding, m.u_d, m.stator_tooth, m.motor_speed,
    m.i_d, m.i_q, m.pm, m.stator_yoke, m.ambient, m.torque,
    sqrt(v.i_d * v.i_d + v.i_q * v.i_q)         AS i_s,
    sqrt(v.u_d * v.u_d + v.u_q * v.u_q)         AS u_s,
    v.i_d * v.i_d + v.i_q * v.i_q               AS i_s_sq,
    abs(m.motor_speed)                          AS speed_abs,
    (v.speed / 1000.0) * (v.speed / 1000.0)     AS speed_sq,
    -- момент [Н*м] * угловая скорость [рад/с] / 1000
    v.torque * v.speed * pi() / 30000.0         AS mech_power_kw
FROM cleaned.measurements AS m
-- В данных встречаются значения порядка 1e-200. Их произведение меньше
-- наименьшего числа двойной точности, и PostgreSQL сообщает об ошибке.
-- Поэтому исчезающе малые значения перед умножением заменяются нулем.
CROSS JOIN LATERAL (
    SELECT
        enriched.tiny_to_zero(m.i_d)         AS i_d,
        enriched.tiny_to_zero(m.i_q)         AS i_q,
        enriched.tiny_to_zero(m.u_d)         AS u_d,
        enriched.tiny_to_zero(m.u_q)         AS u_q,
        enriched.tiny_to_zero(m.motor_speed) AS speed,
        enriched.tiny_to_zero(m.torque)      AS torque
) AS v;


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
