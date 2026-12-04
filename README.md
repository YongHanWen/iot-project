# Edge Vision-Based Digital Meter Reading and Remote Inspection System

A camera on a Raspberry Pi reads a 7-segment kWh meter, so nobody has to walk to the meter and write the number down. The reading and the temperature and humidity next to the meter go over MQTT to a laptop. The laptop checks each reading, stores it in PostgreSQL, tracks energy use against a budget, and shows it all on a live web dashboard.

Term project for NTU COMME5047 Introduction to the Internet of Things. Industry partner: NEXCOM International Co., Ltd.

## How it fits together

```
 Tablet                    Raspberry Pi 4                         Laptop (WSL2 Ubuntu)
 ┌──────────────┐  photo   ┌──────────────────────────┐   MQTT    ┌──────────────────────────┐
 │ mock digital │ ───────▶ │ Pi Camera → OCR → vote   │ ────────▶ │ server.js (Node.js)      │
 │ meter        │          │ AM2302 / DHT22 (GPIO 4)  │           │  validate → PostgreSQL   │
 │ (fake_meter  │          │ meter_agent.py           │           │  budget + env flags      │
 │  .html)      │          │                          │           │  dashboard on :3000      │
 └──────────────┘          └──────────────────────────┘           └──────────────────────────┘
```

| Part | Where | What it does |
|---|---|---|
| Mock digital meter | `tools/fake_meter.html`, on a tablet | Draws a 6-digit 7-segment kWh display (LCD or LED style) that counts up. Stands in for a real meter in tests. |
| Edge agent | `edge/`, on the Raspberry Pi | Takes 5 photos, reads each with OCR, publishes only if at least 3 agree. Reads temperature and humidity in a background thread. |
| Backend | `backend/server.js`, on the laptop | Receives MQTT, rejects bad readings, computes ΔkWh and power, checks the budget, raises environment flags, serves the dashboard and REST API. |
| Database | `db/schema.sql` | PostgreSQL tables for meters, readings, budgets and environment data. |
| Simulator | `simulator/simulate_pi.py` | Sends realistic meter readings, including occasional OCR mistakes, so the backend can run without the Pi. |

## Repository layout

```
├─ setup.sh               one-time system setup on the laptop (needs sudo)
├─ run.sh                 start backend + simulator; `bash run.sh stop` to stop
├─ db/schema.sql          database schema (safe to re-run)
├─ backend/
│  ├─ server.js           MQTT ingest, validation, budget, environment flags, REST, Socket.IO
│  └─ public/index.html   dashboard
├─ simulator/
│  └─ simulate_pi.py      fake edge node for testing without hardware
├─ edge/                  runs on the Raspberry Pi
│  ├─ meter_agent.py      main program: camera → OCR → MQTT, plus temperature/humidity
│  ├─ camera.py           opens the camera once and locks exposure
│  ├─ sevenseg.py         reads a 7-segment display from one photo
│  ├─ tracker.py          keeps the digit boxes on the digits if the display moves
│  ├─ autocal.py          finds the digits automatically
│  ├─ calibrate.py        saves where the digits are (calibration.json)
│  ├─ env_sensor.py       AM2302 / DHT22 temperature and humidity
│  ├─ capture.py          take test photos
│  ├─ ocr_test.py         run the OCR on saved photos
│  ├─ env_test.py         check the temperature/humidity sensor on its own
│  └─ simulate_pi.py      copy of the simulator
└─ tools/fake_meter.html  mock digital meter page for the tablet
```

## Quick start: software only (no Pi needed)

On the laptop, in WSL2 Ubuntu:

```bash
sudo bash setup.sh   # once: installs Node.js, PostgreSQL, Mosquitto, Python venv; creates the database
bash run.sh          # starts the backend and the simulator
```

Open http://localhost:3000. Readings arrive every 5 s. The simulator runs at 60× real time by default, so the budget moves quickly. Change this with `TIME_SCALE=1 bash run.sh`.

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

Open `tools/fake_meter.html` in the tablet's browser, or use a real meter. Mount the camera 20–30 cm away. Then, on the Pi:

```bash
cd edge
python3 calibrate.py              # takes a photo and finds the digits; check calibration_check.png
python3 ocr_test.py photos/*.jpg  # optional: test the OCR on saved photos
```

If automatic calibration fails, run `python3 calibrate.py --manual <photo>` from the Pi desktop and click the 4 corners of the digit area.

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

### 4. Start the backend for real hardware

`run.sh` always starts the simulator and sets `SIM_TIME_SCALE=60`, so don't use it with the real Pi. Start the backend on its own at real-time speed:

```bash
cd backend
npm install                                   # first time only
MQTT_URL=mqtt://<broker address>:1883 node server.js
```

If Mosquitto runs on the Pi, use the Pi's IP address here and `--host localhost` on the Pi.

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

**Budget.** The backend adds up ΔkWh since the start of the day or month. It warns at a set percentage (default 80%) and alarms at 100%. The limit and the warning percentage can be changed from the dashboard.

**Environment flags.** Each temperature/humidity message is checked against limits that can be edited from the dashboard. Every flag is logged as an event with a start and end time.

| Flag | Raised when |
|---|---|
| High temperature | Temperature is at or above the warning or alarm limit (default 35 / 40 °C) |
| High humidity | Humidity is at or above the warning or alarm limit (default 70 / 80 %RH) |
| Condensation risk | Temperature is within the dew-point margin of the dew point (default 3 °C; alarm at 1 °C) |
| Rapid temperature rise | Temperature rose by `rise_c` within `rise_window_min` (default 3 °C in 10 min) |
| Meter unreadable in humid air | Humidity is high, the Pi is online, but no meter reading has arrived for `READING_GAP_SEC` |
| Sensor value stuck | Identical values for `ENV_STUCK_MIN` minutes |
| Sensor offline | No environment data for `ENV_OFFLINE_SEC` seconds |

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
| `BUDGET_TZ` | `Asia/Singapore` | Time zone for the start of the budget day or month |
| `ENV_OFFLINE_SEC` | 60 | No environment data for this long → sensor offline |
| `READING_GAP_SEC` | 60 | No meter reading for this long (in humid air) → meter may be fogged |
| `ENV_STUCK_MIN` | 30 | Identical environment values for this long → sensor stuck |

## REST API

| Method | Path | Returns / does |
|---|---|---|
| GET | `/api/meters` | All meters |
| GET | `/api/readings/:meter` | Latest meter readings |
| GET | `/api/budget/:meter` | Budget status |
| PUT | `/api/budget/:meter` | Change the budget limit, warning % or period |
| GET | `/api/env/:meter` | Latest environment readings, active flags and limits |
| GET | `/api/env-events/:meter` | Environment event log |
| PUT | `/api/env-limits/:meter` | Change the environment limits |
| GET | `/api/health` | Database and MQTT status |

The dashboard also receives live updates over Socket.IO: `reading`, `budget`, `alarm`, `edge_status`, `env`, `env_flags` and `env_limits`.

## Known limits

- The database password is in `setup.sh` and the default `DATABASE_URL`. Change it before sharing a deployment.
- The dashboard loads some libraries from the internet, so it needs a connection to style the page and draw charts.
- Tests so far use the mock digital meter on a tablet. A real LCD behind glass adds glare, and a multiplexed LED display can flicker.

## Team

Zi Xian Liew and Han Wen Yong

Instructors: Prof. Alexander (Alex) I-Chi Lai (National Taiwan University) and Prof. Shu-Han Liao (Tamkang University)

Industry mentor: Maverick Liu, Product Development Manager, NEXCOM International Co., Ltd.
