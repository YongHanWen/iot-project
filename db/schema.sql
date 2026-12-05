-- Edge Vision-Based Digital Meter Reading System: schema (idempotent)

CREATE TABLE IF NOT EXISTS meters (
    meter_id      VARCHAR(32) PRIMARY KEY,
    location      TEXT        NOT NULL,
    display_type  VARCHAR(16) NOT NULL DEFAULT '7SEG_LCD'
                  CHECK (display_type IN ('7SEG_LCD', '7SEG_LED')),
    digits        SMALLINT    NOT NULL DEFAULT 6,
    decimals      SMALLINT    NOT NULL DEFAULT 1,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS readings (
    id            BIGSERIAL PRIMARY KEY,
    meter_id      VARCHAR(32) NOT NULL REFERENCES meters(meter_id),
    ts            TIMESTAMPTZ NOT NULL,              -- capture time at the edge
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    raw_text      VARCHAR(32),                       -- string the OCR read off the display
    kwh           NUMERIC(12,3) NOT NULL,            -- cumulative register value
    delta_kwh     NUMERIC(12,3),                     -- vs previous valid reading (NULL if rejected/first)
    power_w       NUMERIC(10,1),                     -- derived instantaneous power
    confidence    REAL,                              -- OCR confidence 0..1
    is_valid      BOOLEAN NOT NULL DEFAULT true,
    reject_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_readings_meter_ts ON readings (meter_id, ts DESC);

CREATE TABLE IF NOT EXISTS budgets (
    id             SERIAL PRIMARY KEY,
    meter_id       VARCHAR(32) NOT NULL UNIQUE REFERENCES meters(meter_id),
    period         VARCHAR(8)  NOT NULL DEFAULT 'daily' CHECK (period IN ('daily','monthly')),
    limit_kwh      NUMERIC(10,3) NOT NULL CHECK (limit_kwh > 0),
    warn_pct       SMALLINT NOT NULL DEFAULT 80 CHECK (warn_pct BETWEEN 1 AND 100),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO meters (meter_id, location, display_type, digits, decimals)
VALUES ('MTR-01', 'Lab bench (mock digital meter)', '7SEG_LCD', 6, 1)
ON CONFLICT (meter_id) DO NOTHING;

INSERT INTO budgets (meter_id, period, limit_kwh, warn_pct)
VALUES ('MTR-01', 'daily', 6.0, 80)
ON CONFLICT (meter_id) DO NOTHING;

-- ---------- Environment (AM2302 temperature / humidity next to the meter) ----------
CREATE TABLE IF NOT EXISTS env_readings (
    id            BIGSERIAL PRIMARY KEY,
    meter_id      VARCHAR(32) NOT NULL REFERENCES meters(meter_id),
    ts            TIMESTAMPTZ NOT NULL,              -- measurement time at the edge
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    temp_c        NUMERIC(5,1) NOT NULL,
    rh            NUMERIC(5,1) NOT NULL,             -- relative humidity %
    dew_point_c   NUMERIC(5,1),
    flags         TEXT[] NOT NULL DEFAULT '{}'       -- flags active after this reading
);
CREATE INDEX IF NOT EXISTS idx_env_meter_ts ON env_readings (meter_id, ts DESC);

-- One row per flag episode: when it was raised, its worst level, when it cleared (audit trail)
CREATE TABLE IF NOT EXISTS env_events (
    id            BIGSERIAL PRIMARY KEY,
    meter_id      VARCHAR(32) NOT NULL REFERENCES meters(meter_id),
    flag          VARCHAR(32) NOT NULL,
    level         VARCHAR(8)  NOT NULL CHECK (level IN ('warning','alarm')),
    message       TEXT NOT NULL,
    raised_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    cleared_at    TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_env_events_open ON env_events (meter_id) WHERE cleared_at IS NULL;

-- Thresholds, editable from the dashboard
CREATE TABLE IF NOT EXISTS env_limits (
    meter_id        VARCHAR(32) PRIMARY KEY REFERENCES meters(meter_id),
    temp_warn_c     NUMERIC(4,1) NOT NULL DEFAULT 35,
    temp_alarm_c    NUMERIC(4,1) NOT NULL DEFAULT 40,
    rh_warn         NUMERIC(4,1) NOT NULL DEFAULT 70,
    rh_alarm        NUMERIC(4,1) NOT NULL DEFAULT 80,
    dew_margin_c    NUMERIC(4,1) NOT NULL DEFAULT 3,     -- temp - dew point below this => condensation risk
    rise_c          NUMERIC(4,1) NOT NULL DEFAULT 3,     -- temperature rise ...
    rise_window_min SMALLINT     NOT NULL DEFAULT 10,    -- ... within this many minutes => rapid rise
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
);

INSERT INTO env_limits (meter_id) VALUES ('MTR-01') ON CONFLICT (meter_id) DO NOTHING;

-- ---------- Sensor validation (safe to re-run) ----------
-- Rejected temperature/humidity messages are stored too (is_valid = false + reason), like meter readings,
-- and are left out of the flags, the charts and the reading link.
ALTER TABLE env_readings ADD COLUMN IF NOT EXISTS is_valid      BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE env_readings ADD COLUMN IF NOT EXISTS reject_reason TEXT;
ALTER TABLE env_readings ALTER COLUMN temp_c DROP NOT NULL;   -- an unparseable message has no value
ALTER TABLE env_readings ALTER COLUMN rh     DROP NOT NULL;
CREATE INDEX IF NOT EXISTS idx_env_valid_ts ON env_readings (meter_id, ts DESC) WHERE is_valid;

-- ---------- Duplicate protection and env link (added Dec 2026; safe to re-run) ----------
-- MQTT QoS 1 can deliver a message twice. A repeat has the same meter, timestamp and seq, so it is skipped.
ALTER TABLE readings     ADD COLUMN IF NOT EXISTS seq INTEGER;
ALTER TABLE env_readings ADD COLUMN IF NOT EXISTS seq INTEGER;
CREATE UNIQUE INDEX IF NOT EXISTS ux_readings_meter_ts_seq ON readings (meter_id, ts, seq) WHERE seq IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_env_meter_ts_seq ON env_readings (meter_id, ts, seq) WHERE seq IS NOT NULL;

-- Each meter reading points to the temperature/humidity reading closest in time (at most ENV_JOIN_SEC apart)
ALTER TABLE readings ADD COLUMN IF NOT EXISTS env_id BIGINT REFERENCES env_readings(id);

-- A view holds no data, so it is dropped and rebuilt: this also replaces any older version of it
-- (CREATE OR REPLACE cannot change a view's columns).
DROP VIEW IF EXISTS readings_with_env;
CREATE VIEW readings_with_env AS
SELECT r.*, e.temp_c, e.rh, e.dew_point_c
  FROM readings r LEFT JOIN env_readings e ON e.id = r.env_id;
