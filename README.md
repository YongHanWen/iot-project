# Edge Vision-Based Digital Meter Reading and Remote Inspection System

A camera on a Raspberry Pi reads a 7-segment kWh meter, so nobody has to walk to the meter and write the number down. The reading and the temperature and humidity next to the meter go over MQTT to a laptop. The laptop checks each reading, stores it in PostgreSQL, tracks energy use against a budget, and shows it all on a live web dashboard.

Term project for NTU COMME5047 Introduction to the Internet of Things. Industry partner: NEXCOM International Co., Ltd.

## How it fits together

```
 Tablet                    Raspberry Pi 4                         Laptop (WSL2 Ubuntu)
 ┌──────────────┐  photo   ┌──────────────────────────┐   MQTT    ┌──────────────────────────┐
 │ mock digital │ ───────▶ │ Pi Camera → OCR → vote   │ ────────▶ │ server.js (Node.js)      │
 │ meter        │          │ AM2302 / DHT22 (GPIO 4)  │           │  validate → PostgreSQL   │
 │ (mock_meter  │          │ meter_agent.py           │           │  budget + env flags      │
 │  .html)      │          │                          │           │  dashboard on :3000      │
 └──────────────┘          └──────────────────────────┘           └──────────────────────────┘
```

| Part | Where | What it does |
|---|---|---|
| Mock digital meter | `mock_meter.html`, on a tablet | Draws a 6-digit 7-segment kWh display (LCD or LED style) that counts up. Stands in for a real meter in tests. |
| Edge agent | `edge/`, on the Raspberry Pi | Takes 5 photos, reads each with OCR, publishes only if at least 3 agree. Reads temperature and humidity in a background thread. |
| Backend | `backend/server.js`, on the laptop | Receives MQTT, rejects bad readings, computes ΔkWh and power, checks the budget, raises environment flags, serves the dashboard and REST API. |
| Database | `db/schema.sql` | PostgreSQL tables for meters, readings, budgets and environment data. |
| Simulator | `simulator/simulate_pi.py` | Sends realistic meter readings, including occasional OCR mistakes, and temperature/humidity, so the backend can run without the Pi. |

## Repository layout

```
├─ setup.sh               one-time system setup on the laptop (needs sudo)
├─ run.sh                 start the backend (with or without the simulator); `bash run.sh stop` to stop
├─ mock_meter.html        mock digital meter page for the tablet
├─ db/schema.sql          database schema (safe to re-run)
├─ backend/
│  ├─ server.js           MQTT ingest, validation, budget, environment flags, REST, Socket.IO
│  ├─ env.js              environment rules: sensor validation, dew point, flags, events (no I/O)
│  ├─ test/env.test.js    unit tests for env.js (`cd backend && node --test`)
│  └─ public/
│     ├─ index.html        dashboard
│     └─ vendor/           Chart.js, Tailwind CSS and the 7-segment font, served locally (no internet needed)
├─ docs/env_feature.md    every environment rule, default and interface, as built (for the report)
├─ simulator/
│  └─ simulate_pi.py      stands in for the Pi when testing without hardware
├─ edge/                  runs on the Raspberry Pi
│  ├─ meter_agent.py      main program: camera → OCR → MQTT, plus temperature/humidity
│  ├─ camera.py           opens the camera once and locks exposure
│  ├─ sevenseg.py         reads a 7-segment display from one photo
│  ├─ tracker.py          keeps the digit boxes on the digits if the display moves
│  ├─ autocal.py          finds the digits automatically
│  ├─ calibrate.py        saves where the digits are (calibration.json; per device, not in the repo)
│  ├─ env_sensor.py       AM2302 / DHT22 temperature and humidity
│  ├─ capture.py          take test photos
│  ├─ ocr_test.py         run the OCR on saved photos
│  ├─ env_test.py         check the temperature/humidity sensor on its own
│  └─ install_service.sh  run meter_agent.py on boot (systemd)
```

## Quick start: software only (no Pi needed)

On the laptop, in WSL2 Ubuntu:

```bash
sudo bash setup.sh   # once: installs Node.js, PostgreSQL, Mosquitto, Python venv; creates the database
bash run.sh          # starts the backend and the simulator
```

Open http://localhost:3000. Meter readings arrive every 5 s and temperature/humidity every 10 s. The simulator runs at 60× real time by default, so the budget moves quickly. Change this with `TIME_SCALE=1 bash run.sh`.

To see the environment flags, start the simulator with a scenario, e.g. `ENV_SCENARIO=hot bash run.sh`:

| Scenario | What happens |
|---|---|
| `normal` | About 25 °C and 60 %RH, no flags |
| `hot` | Rapid rise, high temperature warning, then alarm, then back down: every flag and event closes |
| `humid` | Condensation risk, high humidity warning, then alarm; drops to between the warning and alarm levels (the alarm event closes, a warning event opens), then back to normal |
| `fault` | Nulls, out-of-range values, a one-sample spike, skipped and duplicate messages: rejected with reasons; no temperature or humidity flag fires, but "Sensor offline" is raised once, because no valid reading arrives for over 60 s |
| `off` | No temperature/humidity at all: the dashboard shows **No data** and **Sensor offline** |

The scenario levels follow the thresholds set on the dashboard. With messages every 10 s, `hot` and `humid` take about 6–8 minutes.

To test the environment while the real Pi reads the meter, send only temperature/humidity from the laptop and stop the Pi's own sensor messages:

```bash
# Pi:      python3 meter_agent.py --host localhost --no-env
# laptop:  simulator/.venv/bin/python simulator/simulate_pi.py --no-meter --env-scenario hot --host <Pi address>
```

Logs are in `logs/`. Stop everything with `bash run.sh stop`.

## Running with the Raspberry Pi

### 1. Wire and enable the AM2302 / DHT22 (optional)

| Wire | Pi pin |
|---|---|
| Red (3.3 V) | pin 1 |
| Black (GND) | pin 6 |
| Yellow (data) | pin 7 (GPIO 4) |

Add this line to `/boot/firmware/config.txt` and reboot. The built-in `dht11` driver also reads the DHT22.

```
dtoverlay=dht11,gpiopin=4
```

Check it with `python3 edge/env_test.py`. Breathe on the sensor: the humidity should rise. If no sensor is found, the meter readings still work.

### 2. Point the camera at the meter

Open `mock_meter.html` in the tablet's browser, or use a real meter. Mount the camera 20–30 cm away and keep it fixed. Then, on the Pi:

```bash
cd edge
python3 calibrate.py              # takes a photo and finds the digits; check calibration_check.png
python3 ocr_test.py photos/*.jpg  # optional: test the OCR on saved photos
```

If automatic calibration fails, run `python3 calibrate.py --manual <photo>` from the Pi desktop and click the 4 corners of the digit area.

Calibration is only a starting point: `meter_agent.py` re-finds the digits in every photo (`tracker.py`), so it follows small shifts, tilt and distance changes, and searches the whole photo after a big move. If there is no `calibration.json`, the agent finds the digits by itself in the first photo.

### 3. Start the edge agent

```bash
python3 meter_agent.py --host <broker address>
```

Useful options:

| Option | Default | Meaning |
|---|---|---|
| `--interval` | 5 | Seconds between readings |
| `--frames` | 5 | Photos per reading |
| `--min-votes` | 3 | Photos that must agree |
| `--min-conf` | 0.8 | Confidence needed per photo |
| `--exposure` | auto | Fixed exposure in µs; try `20000` if an LED display shows stripes |
| `--env-interval` | 10 | Seconds between temperature/humidity reads |
| `--no-env` | off | Don't use the sensor |
| `--meter` | `MTR-01` | Meter ID used in the MQTT topics |

Edge dependencies: `picamera2`, OpenCV (`cv2`), NumPy, and `paho-mqtt`.

To start the agent automatically on boot, and restart it if it crashes:

```bash
bash install_service.sh                  # broker on this Pi; add any meter_agent.py options after it
journalctl -u meter-agent -f             # watch its output
```

### 4. Start the backend for real hardware

Start the backend **without** the simulator. Two publishers on the same meter give duplicate, jumping readings.

```bash
bash run.sh stop                                              # make sure the simulator is not running
MQTT_URL=mqtt://<broker address>:1883 bash run.sh backend     # real-time speed (x1)
```

If the mock digital meter runs faster than real time, give the backend the same speed so the power figure is right, e.g. `TIME_SCALE=60` for ×60.

If Mosquitto runs on the Pi, use the Pi's IP address here and `--host localhost` on the Pi. Mosquitto on the Pi must accept connections from the laptop: `/etc/mosquitto/conf.d/lan.conf` with `listener 1883 0.0.0.0` and `allow_anonymous true` (local network only).

### Day to day

- The Pi's IP address can change when it rejoins Wi-Fi. Check it on the Pi with `hostname -I` and use it in `MQTT_URL` and `ssh`.
- Only one program can use the camera. Stop the agent (or `sudo systemctl stop meter-agent`) before `capture.py`, `calibrate.py` or `ocr_test.py`.
- The backend rejects a reading that is lower than the last valid one (*register rollback*) or more than `MAX_DELTA_KWH` higher (*implausible jump*). With the mock meter this happens if the page is reloaded or kept running while the backend is off. Pause the mock meter (Space) when you stop the backend, or clear the old readings (energy totals restart from 0; temperature/humidity data is kept):

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

## MQTT topics

| Topic | From → to | Content |
|---|---|---|
| `ntu/iot/lab/<meter>/reading` | Pi → backend | `{meter_id, ts, raw_text, kwh, confidence, display_type, fw, seq}` every 5 s, QoS 1 |
| `ntu/iot/lab/<meter>/env` | Pi → backend | `{meter_id, ts, temp_c, rh, dew_point_c, sensor, seq}` every 10 s, QoS 1 |
| `ntu/iot/lab/<meter>/status` | Pi → all | `online` / `offline` (retained, Last Will) |
| `ntu/iot/lab/<meter>/alarm` | backend → all | Budget state change (retained) |
| `ntu/iot/lab/<meter>/env_alarm` | backend → all | Active environment flags (retained) |

## What the backend checks

**Meter readings.** A reading is rejected, stored with a reason, and kept out of the energy totals if:

1. the display text could not be parsed;
2. the OCR confidence is below `MIN_CONFIDENCE`;
3. the value is lower than the last valid reading (the register cannot go backwards);
4. the value jumped by more than `MAX_DELTA_KWH` in one reading.

**Delivery.** The backend keeps a persistent MQTT session, so the broker holds readings sent while the laptop is asleep or restarting and delivers them when it reconnects. Messages are handled one at a time, in order. A message that arrives twice (same meter, timestamp and `seq`) is stored once.

**Linked environment.** Each meter reading, valid or rejected, is linked to the temperature/humidity reading closest in time (`readings.env_id`). The view `readings_with_env` joins the two for analysis, and the dashboard's readings table shows the linked air temperature and humidity.

**Budget.** The backend adds up ΔkWh since the start of the day or month. It warns at a set percentage (default 80%) and alarms at 100%. The limit and the warning percentage can be changed from the dashboard.

**Temperature and humidity.** The Pi retries failed sensor reads, drops impossible values and single-read spikes (more than 5 °C or 20 %RH from the recent median) and sends the median of the last 3 reads. The backend then rejects, and stores with a reason (`is_valid = false`):

1. *unparseable*: temperature or humidity missing, null or not a number;
2. *out of range*: outside the sensor's range (−40 to 80 °C, 0 to 100 %RH);
3. *implausible step*: more than `ENV_MAX_STEP_C` / `ENV_MAX_STEP_RH` from the previous valid reading (if that one is at most `ENV_STEP_WINDOW_S` old). If the next reading agrees with the rejected one, the jump was real and is accepted, so a real fast rise still raises *Rapid temperature rise*; a one-sample spike is never confirmed.

Rejected messages do not change flags or charts. Dew point uses the Magnus formula with a = 17.625 and b = 243.04 °C, on the Pi and in the backend; humidity 0 gives no dew point.

**Environment flags.** Each valid temperature/humidity message is checked against limits that can be edited from the dashboard (a change applies at once). A flag has two levels, warning and alarm. It rises at its limit but only clears, or steps down from alarm to warning, once the value is `ENV_HYST_C` / `ENV_HYST_RH` past the limit, so it does not flicker. Every flag is logged as an event with a start and end time; when its level changes, the open event closes and a new one opens at the new level.

| Flag | Raised when |
|---|---|
| High temperature | Temperature is at or above the warning or alarm limit (default 35 / 40 °C) |
| High humidity | Humidity is at or above the warning or alarm limit (default 70 / 80 %RH) |
| Condensation risk | Temperature is within the dew-point margin of the dew point (default 3 °C; alarm at 1 °C) |
| Rapid temperature rise | Temperature rose by `rise_c` within `rise_window_min` (default 3 °C in 10 min) |
| Meter unreadable in humid air | Humidity is high, the Pi is online, but no meter reading has arrived for `READING_GAP_SEC` |
| Sensor value stuck | Identical values for `ENV_STUCK_MIN` minutes |
| Sensor offline | No valid environment data for `ENV_OFFLINE_SEC` seconds; the dashboard's environment card then shows **No data · last seen** |

## Backend settings

Set these as environment variables before `node server.js`.

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | 3000 | Dashboard and API port |
| `MQTT_URL` | `mqtt://localhost:1883` | MQTT broker |
| `DATABASE_URL` | `postgres://meter:meter_pass@localhost:5432/meters_db` | PostgreSQL |
| `MIN_CONFIDENCE` | 0.8 | Reject OCR reads below this |
| `MAX_DELTA_KWH` | 1.0 | Reject larger jumps per reading |
| `SIM_TIME_SCALE` | 1 | Must match the simulator's `--time-scale` (`run.sh` sets 60) |
| `POWER_WINDOW` | 6 | Readings averaged for the power estimate |
| `BUDGET_TZ` | `Asia/Taipei` | Time zone for the start of the budget day or month |
| `ENV_OFFLINE_SEC` | 60 | No valid environment data for this long → sensor offline, card shows No data |
| `ENV_MAX_STEP_C` / `ENV_MAX_STEP_RH` | 5 / 15 | Larger step from the previous valid reading → implausible step |
| `ENV_STEP_WINDOW_S` | 90 | Step check only against a previous reading at most this old |
| `ENV_HYST_C` / `ENV_HYST_RH` | 0.5 / 2 | Hysteresis for clearing or stepping down a flag |
| `READING_GAP_SEC` | 60 | No meter reading for this long (in humid air) → meter may be fogged |
| `ENV_STUCK_MIN` | 30 | Identical environment values for this long → sensor stuck |
| `ENV_JOIN_SEC` | 30 | Link each meter reading to the temperature/humidity reading closest in time, at most this far apart |

## REST API

| Method | Path | Returns / does |
|---|---|---|
| GET | `/api/meters` | All meters |
| GET | `/api/readings/:meter` | Latest meter readings (`?limit=N`), or the last M minutes (`?minutes=M`) |
| GET | `/api/budget/:meter` | Budget status |
| PUT | `/api/budget/:meter` | Change the budget limit, warning % or period |
| GET | `/api/env/:meter` | Valid environment readings (`?limit=N` or `?minutes=M`), active flags, limits, `stale`, `last_seen` and the last 10 rejected messages |
| GET | `/api/env-events/:meter` | Environment event log |
| PUT | `/api/env-limits/:meter` | Change the environment limits (flags are re-checked at once) |
| GET | `/api/analysis/env-rejections/:meter?hours=24` | OCR rejection rate per 2 °C temperature band and per dew-point-margin band, each with a 95% (Wilson) interval |
| GET | `/api/health` | Database and MQTT status |

The dashboard also receives live updates over Socket.IO: `reading`, `budget`, `alarm`, `edge_status`, `env`, `env_flags`, `env_limits`, `env_stale` and `env_rejected`.

All charts share one time span (15 min, 1 h or 24 h) and one time axis, so events line up across charts.

## Tests

```bash
cd backend && node --test
```

Covers the dew point, humidity 0, every sensor validation rule, spike vs real rise, the event state machine with hysteresis, and the Wilson interval. The full environment rules are in `docs/env_feature.md`.

## Dashboard styles

The dashboard's CSS (`backend/public/vendor/tailwind.css`) is built from the Tailwind classes used in `index.html`. If you add new classes, rebuild it:

```bash
npx tailwindcss@3.4.16 -o backend/public/vendor/tailwind.css --content backend/public/index.html --minify
```

## Known limits

- The database password is in `setup.sh` and the default `DATABASE_URL`. Change it before sharing a deployment.
- Tests so far use the mock digital meter on a tablet. A real LCD behind glass adds glare, and a multiplexed LED display can flicker.

## Team

Zi Xian Liew and Han Wen Yong

Instructors: Prof. Alexander (Alex) I-Chi Lai (National Taiwan University) and Prof. Shu-Han Liao (Tamkang University)

Industry mentor: Maverick Liu, Product Development Manager, NEXCOM International Co., Ltd.
