-- Test A: 1-hour accuracy run. Summarises the meter readings stored between :start and :end.
-- Run on the laptop:
--   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db \
--     -v start='2026-12-08 14:00+08' -v end='2026-12-08 15:00+08' -f docs/tests/test_a.sql
-- Assumes the mock digital meter ran at a FIXED load and speed for the whole window
-- (e.g. 1,200 W at x60, so the register rises 0.1 kWh every 5 s). Add -v speed=N if the speed was not x60.

\if :{?speed}
\else
\set speed 60
\endif

\echo '== A1. Readings by result (valid, or the reason they were rejected)'
SELECT CASE WHEN is_valid THEN 'valid' ELSE split_part(reject_reason, ' (', 1) END AS result,
       count(*) AS n
FROM readings WHERE ts >= :'start' AND ts < :'end'
GROUP BY 1 ORDER BY 2 DESC;

\echo '== A2. Energy step between valid readings (expect mostly 0.1; 0.2 or more after a skipped round)'
SELECT delta_kwh, count(*) AS n
FROM readings WHERE is_valid AND ts >= :'start' AND ts < :'end'
GROUP BY 1 ORDER BY 1;

\echo '== A3. Wrong-value check: straight line through the valid readings; a reading more than 0.15 kWh off it is suspect'
WITH v AS (SELECT kwh::float AS kwh, extract(epoch FROM ts) AS t
           FROM readings WHERE is_valid AND ts >= :'start' AND ts < :'end'),
     f AS (SELECT regr_slope(kwh, t) AS b, regr_intercept(kwh, t) AS a FROM v)
SELECT count(*)                                                         AS valid_readings,
       round((min(f.b) * 3.6e6 / :speed)::numeric)                      AS fitted_load_w,
       count(*) FILTER (WHERE abs(v.kwh - (f.a + f.b * v.t)) > 0.15)    AS suspect_readings,
       round(max(abs(v.kwh - (f.a + f.b * v.t)))::numeric, 3)           AS worst_offset_kwh,
       min(v.kwh) AS first_kwh, max(v.kwh) AS last_kwh
FROM v, f;

\echo '== A4. The suspect readings, if any (check each against the video or the tablet)'
WITH v AS (SELECT ts, kwh::float AS kwh, extract(epoch FROM ts) AS t
           FROM readings WHERE is_valid AND ts >= :'start' AND ts < :'end'),
     f AS (SELECT regr_slope(kwh, t) AS b, regr_intercept(kwh, t) AS a FROM v)
SELECT to_char(ts AT TIME ZONE 'Asia/Taipei', 'HH24:MI:SS') AS time, kwh,
       round((v.kwh - (f.a + f.b * v.t))::numeric, 3) AS offset_kwh
FROM v, f WHERE abs(v.kwh - (f.a + f.b * v.t)) > 0.15 ORDER BY ts;

\echo '== A5. Meter readings linked to a temperature/humidity reading'
SELECT count(*) FILTER (WHERE env_id IS NOT NULL) AS linked, count(*) AS total
FROM readings WHERE ts >= :'start' AND ts < :'end';

\echo '== A6. Temperature/humidity messages stored (valid / rejected)'
SELECT is_valid, count(*) AS n, round(avg(temp_c), 1) AS mean_temp_c, round(avg(rh), 1) AS mean_rh
FROM env_readings WHERE ts >= :'start' AND ts < :'end' GROUP BY 1;
