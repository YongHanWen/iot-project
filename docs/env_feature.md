# Environment monitoring (AM2302 / DHT22): rules as implemented

This describes the code in `backend/env.js` (rules) and `backend/server.js` (I/O) exactly as built.
Defaults are given in brackets; settings marked *env var* are read at backend start, thresholds marked
*dashboard* are stored in the `env_limits` table and can be changed live.

## Data flow

| Step | Where | What |
|---|---|---|
| 1 | Pi, `env_sensor.py` | Reads the AM2302 through the Linux `dht11` driver every **10 s** (`--env-interval`); retries missed reads, drops one-off spikes (> 5 °C or > 20 %RH), takes the median of the last 3 |
| 2 | Pi, `meter_agent.py` | Publishes JSON on `ntu/iot/lab/<meter>/env` (QoS 1) |
| 3 | Laptop, `server.js` | Validates, stores in `env_readings`, evaluates flags, opens/closes events, pushes to the dashboard |

Payload (Pi → backend): `{"meter_id","ts","temp_c","rh","dew_point_c","sensor","seq"}`.
`rh` is relative humidity in %; `rh_pct` is accepted as an alias. The backend recomputes the dew point itself.

## Validation (every message, before flags and charts)

Checked in this order; a rejected message is stored with `is_valid = false` and `reject_reason`, and does not
change flags, charts or the step baseline.

| Rule | Reason stored |
|---|---|
| `temp_c` or `rh` missing, null, text or not a number | `unparseable` |
| Temperature outside −40 … 80 °C, or humidity outside 0 … 100 %RH | `out of range` |
| Compared with the last valid reading, if that reading is at most **90 s** old (`ENV_STEP_WINDOW_S`): \|ΔT\| > **5 °C** (`ENV_MAX_STEP_C`) or \|ΔRH\| > **15 %RH** (`ENV_MAX_STEP_RH`) | `implausible step (+x °C, +y %RH)` |

**Spikes vs real jumps.** A reading rejected as an implausible step is remembered. If the *next* reading lies
within the step limits of that rejected reading (and within 90 s of it), the jump is real: the next reading is
accepted ("step confirmed") and the rapid-rise rule sees it. A one-sample spike is never confirmed, because the
reading after it is back near the old value. So a real jump costs one reading of delay; a spike costs nothing.

**Dew point** (Magnus formula, Alduchov & Eskridge 1996: a = 17.625, b = 243.04 °C, same on the Pi): γ = ln(RH/100) + a·T/(b+T), Td = b·γ/(a−γ), rounded
to 0.1 °C. RH ≤ 0 gives NULL (ln 0 is undefined) and no condensation flag.
**Dew-point margin** = T − Td.

## Flags

Each flag is either off, `warning` or `alarm`. Flags are evaluated on every valid message (`sensor_offline` by a
timer). **Hysteresis:** a flag rises *at* its limit but only clears, or steps down from alarm to warning, once the
value is past the limit by **0.5 °C** (`ENV_HYST_C`) or **2 %RH** (`ENV_HYST_RH`). This stops on/off flicker
when a value sits on a limit.

| Flag | Raised when | Cleared / stepped down when |
|---|---|---|
| `over_temp` High temperature | warning: T ≥ **35 °C** (`temp_warn_c`, dashboard); alarm: T ≥ **40 °C** (`temp_alarm_c`) | alarm → warning when T < alarm − 0.5; off when T < warning − 0.5 |
| `high_rh` High humidity | warning: RH ≥ **70 %** (`rh_warn`); alarm: RH ≥ **80 %** (`rh_alarm`) | alarm → warning when RH < alarm − 2; off when RH < warning − 2 |
| `condensation` Condensation risk | warning: margin ≤ **3 °C** (`dew_margin_c`); alarm: margin ≤ **1 °C** (fixed) | alarm → warning when margin > 1.5 °C; off when margin > dew_margin_c + 0.5 |
| `rapid_rise` Rapid temperature rise | warning: T − (lowest valid T in the last **10 min**, `rise_window_min`) ≥ **3 °C** (`rise_c`) | off when that rise < rise_c − 0.5 |
| `display_fog` Meter unreadable in humid air | warning: RH ≥ rh_warn **and** the Pi is online **and** no meter reading has been stored for ≥ **60 s** (`READING_GAP_SEC`) | off when any condition fails (RH side: RH < rh_warn − 2); checked when an env message arrives |
| `sensor_stuck` Sensor value stuck | warning: ≥ 5 valid readings in the last **30 min** (`ENV_STUCK_MIN`), spanning ≥ 90 % of it, all with identical T and RH equal to the current one | off on the first different value |
| `sensor_offline` Sensor offline | warning: no **valid** env reading received for **60 s** (`ENV_OFFLINE_SEC`); checked every 5 s, so it appears 60–65 s after the last reading | off on the next valid reading |

Threshold changes on the dashboard apply **immediately**: the flags are re-evaluated with the latest valid reading.

**Staleness ("No data").** At the same moment `sensor_offline` rises (60 s), the dashboard card shows
*No data · last seen HH:MM:SS*, greys out the values, and marks the other active flags *(last known)*. The API
(`/api/env/:meter` → `stale`, `last_seen`) and Socket.IO (`env_stale`) expose the state.

## Events (audit trail)

Table `env_events` (`id, meter_id, flag, level, message, raised_at, cleared_at`). One **open** event per flag at a time,
always at the flag's current level:

| Change | Effect |
|---|---|
| off → warning / alarm | new event opened |
| warning ↔ alarm (either way) | open event closed (`cleared_at` set), new event opened at the new level |
| same level | event kept; only the live text on the dashboard changes (the event keeps the text it opened with) |
| → off | event closed |

Open events are reloaded at backend start, so a restart neither duplicates nor re-announces them. Every change
publishes retained JSON `{meter_id, flags[], at}` on `ntu/iot/lab/<meter>/env_alarm` and emits `env_flags`.

## Meter readings ↔ environment

- `readings.env_id` → the **valid** `env_readings` row closest in time to the meter reading's `ts`, at most **30 s**
  away (`ENV_JOIN_SEC`); NULL otherwise. View `readings_with_env` = all `readings` columns + `temp_c, rh, dew_point_c`.
- **Duplicates:** an MQTT redelivery repeats the same message. Partial unique indexes on `(meter_id, ts, seq)
  WHERE seq IS NOT NULL` for both tables, a duplicate check before processing, and `INSERT … ON CONFLICT DO NOTHING`
  store it only once. `ts` is part of the key because the Pi's `seq` restarts at 1 whenever `meter_agent.py` restarts.
- **Delivery:** the backend keeps a persistent MQTT session (`clean: false`, client id `meter-backend`), so QoS 1
  messages sent while it is down are delivered when it reconnects; messages are processed one at a time, in order.
- **Power estimate:** computed only once a full window of **6** valid readings (`POWER_WINDOW`) exists; before that
  it is NULL (previously a false 0 W right after startup or a TRUNCATE).

## Report numbers

`GET /api/analysis/env-rejections/MTR-01?hours=24` returns, for meter readings in the period: `readings`, `linked`,
`unlinked` (no environment reading within 30 s, counted apart), and `by_temperature` (2 °C bands) and
`by_dew_point_margin` (under 3, 3 to 6, 6 to 9, 9 °C or more), each band with `n`, `rejected` (`is_valid = false`),
`rate` and `ci95` = [low, high] (**Wilson score interval**, z = 1.96; 5 of 50 gives 0.043–0.214). Rounds the Pi skips
(no 3-of-5 agreement) are never published, so they are not counted.

## Interfaces

| Kind | Name | Notes |
|---|---|---|
| MQTT in | `ntu/iot/lab/+/reading`, `+/status`, `+/env` | messages handled one at a time, in arrival order |
| MQTT out | `ntu/iot/lab/<meter>/alarm` (budget), `…/env_alarm` (environment) | both retained |
| Tables | `env_readings`, `env_events`, `env_limits`; columns `readings.seq`, `readings.env_id`; view `readings_with_env` | |
| REST | `GET /api/env/:meter?minutes=M` or `?limit=N` | valid readings, flags, limits, `stale`, `last_seen`, last 10 rejected |
| REST | `GET /api/env-events/:meter?limit=N` | events, newest first |
| REST | `PUT /api/env-limits/:meter` | change thresholds; re-evaluates flags at once |
| REST | `GET /api/readings/:meter?minutes=M` or `?limit=N` | includes `env_temp_c`, `env_rh`, `env_dew_point_c` |
| REST | `GET /api/analysis/env-rejections/:meter?hours=` | see above |
| Socket.IO | `env`, `env_flags`, `env_limits`, `env_stale`, `env_rejected` | plus the existing `reading`, `budget`, `alarm`, `edge_status` |

## Settings (environment variables, backend)

| Variable | Default | Meaning |
|---|---|---|
| `ENV_MAX_STEP_C` / `ENV_MAX_STEP_RH` | 5 / 15 | implausible-step limits |
| `ENV_STEP_WINDOW_S` | 90 | step check only against a previous reading this recent (s) |
| `ENV_HYST_C` / `ENV_HYST_RH` | 0.5 / 2 | hysteresis |
| `ENV_OFFLINE_SEC` | 60 | no valid reading this long → *No data* + `sensor_offline` (s) |
| `ENV_JOIN_SEC` | 30 | meter ↔ env link window (s) |
| `READING_GAP_SEC` | 60 | meter-reading gap for `display_fog` (s) |
| `ENV_STUCK_MIN` | 30 | stuck-sensor window (min) |


## Testing

- `cd backend && node --test` : dew point, RH = 0, every validation rule, spike vs real rise, the event state
  machine with hysteresis, the Wilson interval.
- `simulator/simulate_pi.py --env-scenario normal|hot|humid|fault|off` (or `ENV_SCENARIO=… bash run.sh`) drives each
  flag end to end. With the real Pi reading the meter: `simulate_pi.py --no-meter …` on the laptop and
  `meter_agent.py --no-env` on the Pi.
