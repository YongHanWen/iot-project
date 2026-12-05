# Edge Vision-Based Digital Meter Reading and Remote Inspection System

A camera on a Raspberry Pi reads a 7-segment kWh meter, so nobody has to walk to the meter and write the number down. The reading, and the air temperature and humidity next to the meter, go over MQTT to a laptop. The laptop checks each reading, stores it in PostgreSQL, tracks energy use against a budget, raises alarms, and shows it all on a live web dashboard.

Term project for NTU COMME5047 Introduction to the Internet of Things. Industry partner: NEXCOM International Co., Ltd.

**Contents**

1. [Project status](#1-project-status)
2. [How it works](#2-how-it-works)
3. [Repository layout](#3-repository-layout)
4. [Set up the laptop (once)](#4-set-up-the-laptop-once), then [what to do after setup](#what-to-do-after-setup)
5. [Path 1: run with the simulator (no Pi)](#5-path-1-run-with-the-simulator-no-pi)
6. [Path 2: run with the Raspberry Pi](#6-path-2-run-with-the-raspberry-pi)
7. [The three tests on the real hardware (A, B, C)](#7-the-three-tests-on-the-real-hardware)
8. [Tests already passed with the simulator](#8-tests-already-passed-with-the-simulator)
9. [Reference: MQTT, checks, database, settings, REST API](#9-reference)
10. [Day to day and troubleshooting](#10-day-to-day-and-troubleshooting)
11. [Known limits and future work](#11-known-limits-and-future-work)
12. [Team](#12-team)

---

## 1. Project status

The project is at the **assembly and test stage** (December 2026).

| Part | Status |
|---|---|
| Backend, database, dashboard | Done. Verified end to end with the simulator (Section 8). |
| Edge OCR on the Pi (`edge/`) | Done in code: camera, automatic calibration, digit tracker, 5-photo vote. Tested on synthetic photos. |
| DHT22 temperature and humidity | Done in code and with the simulator: validation, dew point, 7 flags, events. |
| Reliable delivery | Done: persistent MQTT session, in-order handling, duplicate protection. |
| Offline dashboard, start on boot | Done. |
| **Tests A–C on the real hardware** | **To do.** Step-by-step guide in [Section 7](#7-the-three-tests-on-the-real-hardware). |
| Snapshots, misread recovery, cost, 24 h run, fault drills, temperature/humidity analysis | Future work ([Section 11](#11-known-limits-and-future-work)). |

## 2. How it works

```
 Tablet                    Raspberry Pi 4                         Laptop (WSL2 Ubuntu)
 ┌──────────────┐  photo   ┌──────────────────────────┐   MQTT    ┌──────────────────────────┐
 │ mock digital │ ───────▶ │ Pi Camera → OCR → vote   │ ────────▶ │ server.js (Node.js)      │
 │ meter        │          │ AM2302 / DHT22 (GPIO 4)  │           │  validate → PostgreSQL   │
 │ (mock_meter  │          │ meter_agent.py           │           │  budget + env flags      │
 │  .html)      │          │ Mosquitto broker         │           │  dashboard on :3000      │
 └──────────────┘          └──────────────────────────┘           └──────────────────────────┘
```

Three devices: the **tablet** shows the mock digital meter in place of a real one; the **Raspberry Pi 4** with a Pi Camera and a DHT22 reads the meter and the air and runs the MQTT broker; the **laptop** runs the backend, database and dashboard.

**One meter reading, step by step**

1. Every 5 s the Pi takes 5 photos of the display from the running camera.
2. Each photo is flattened from 4 corners (found by calibration and re-checked on every photo by `tracker.py`), turned black and white (Otsu threshold), and each digit is read from 7 small zones, one per segment. A pattern that is not a digit becomes `?`.
3. The Pi publishes the reading **only if at least 3 of the 5 photos agree, each with confidence ≥ 0.8**. Otherwise the round is skipped. A missing reading is better than a wrong one.
4. The backend checks the value against history (it cannot go down, and cannot jump more than 1 kWh), computes ΔkWh and power, and stores it. A rejected reading is stored with its reason and left out of the totals.
5. The budget is recomputed: warning at 80%, alarm at 100%.
6. The dashboard updates live over Socket.IO.

In parallel, every 10 s the Pi reads the DHT22 and publishes temperature, humidity and dew point on their own topic. The backend validates them, raises environment flags, and links each meter reading to the air at that moment.

## 3. Repository layout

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
├─ docs/
│  ├─ env_feature.md      every environment rule, default and interface, as built
│  └─ tests/test_a.sql    queries that summarise Test A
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

## 4. Set up the laptop (once)

The laptop runs the backend, the database and the dashboard. Do this once, whichever way you later run the system.

**Why WSL2 Ubuntu?** It is not required. The backend is plain Node.js and PostgreSQL, which also run directly on Windows. We use WSL2 because `setup.sh` and `run.sh` are bash scripts for Ubuntu, so the whole setup is one command, and every command in this README (including the test guide in Section 7) is written for that terminal. If you would rather not use WSL2, follow 4.2 instead.

### 4.1 Recommended: WSL2 Ubuntu

First get the code into Ubuntu (skip this if you already have the folder). In the Ubuntu (WSL2) terminal:

```bash
sudo apt-get update && sudo apt-get install -y git   # if git is missing
cd ~
git clone https://github.com/YongHanWen/iot-project.git
cd iot-project
```

Every later laptop command in this README is run from this `iot-project` folder. To get the latest version later: `cd ~/iot-project && git pull`.

Then, still in `~/iot-project`:

```bash
sudo bash setup.sh   # installs Node.js, PostgreSQL, Mosquitto (+ clients), Python venv; creates the database
```

It is done when the last line says `Setup complete: mosquitto=active postgresql=active`. `run.sh` installs the backend's Node packages the first time it runs. **Next: [What to do after setup](#what-to-do-after-setup).**

### 4.2 Alternative: Windows Command Prompt, without WSL

We have not tested this path ourselves; the code has nothing Linux-specific, but the scripts do not run in Command Prompt, so each step is done by hand.

1. Get the code: install [Git for Windows](https://git-scm.com/download/win), then `git clone https://github.com/YongHanWen/iot-project.git` and `cd iot-project`. Install [Node.js](https://nodejs.org/) (LTS), [PostgreSQL](https://www.postgresql.org/download/windows/) (remember the `postgres` password; tick *Command Line Tools*), and [Mosquitto](https://mosquitto.org/download/) (for `mosquitto_sub`/`mosquitto_pub`; for Path 1 it is also the local broker). Make sure PostgreSQL's `bin` folder is on your `PATH`.
2. Create the database, in Command Prompt in the project folder:

   ```bat
   psql -U postgres -c "CREATE ROLE meter LOGIN PASSWORD 'meter_pass';"
   psql -U postgres -c "CREATE DATABASE meters_db OWNER meter;"
   set PGPASSWORD=meter_pass
   psql -h localhost -U meter -d meters_db -f db\schema.sql
   cd backend
   npm install
   ```

3. Wherever this README says `bash run.sh backend` with settings in front, set them with `set` and start Node instead:

   ```bat
   cd backend
   set MQTT_URL=mqtt://<pi-ip>:1883
   set SIM_TIME_SCALE=60
   node server.js
   ```

   Stop it with Ctrl+C. For the database commands, run `set PGPASSWORD=meter_pass` first, then `psql -h localhost -U meter -d meters_db ...` as shown.

## What to do after setup

Setup on the laptop is finished when `setup.sh` ends with `Setup complete: mosquitto=active postgresql=active`. Then:

1. **Optional, 2 minutes: check the laptop side works.** In `~/iot-project`, run `bash run.sh`, open http://localhost:3000 in your Windows browser, and watch a reading arrive every 5 s. Then stop it with `bash run.sh stop`. This uses the simulator (Path 1, Section 5); you do not need it again for the real system.
2. **Set up the Raspberry Pi, once:** Section 6, Part A.
3. **Run the real system:** Section 6, Part B. Do this every session.
4. **Run the tests:** Section 7.

Never run the simulator (Path 1) and the Pi (Path 2) at the same time: two programs sending readings for the same meter give duplicate, jumping readings.

## 5. Path 1: run with the simulator (no Pi)

In the WSL2 terminal, in the project folder:

```bash
bash run.sh          # starts the backend and the simulator
```

(Command Prompt: start `node server.js` in `backend` with `set SIM_TIME_SCALE=60`, then in a second window `pip install paho-mqtt` and `python simulator\simulate_pi.py --time-scale 60`.)

Open http://localhost:3000. Meter readings arrive every 5 s and temperature/humidity every 10 s. The simulator runs at 60× real time by default, so the budget moves quickly; change this with `TIME_SCALE=1 bash run.sh`. It also makes an occasional OCR mistake, which the backend rejects.

To see the environment flags, start the simulator with a scenario, e.g. `ENV_SCENARIO=hot bash run.sh`:

| Scenario | What happens |
|---|---|
| `normal` | About 25 °C and 60 %RH, no flags |
| `hot` | Rapid rise, high temperature warning, then alarm, then back down: every flag and event closes |
| `humid` | Condensation risk, high humidity warning, then alarm; drops to between the warning and alarm levels (the alarm event closes, a warning event opens), then back to normal |
| `fault` | Nulls, out-of-range values, a one-sample spike, skipped and duplicate messages: rejected with reasons; no temperature or humidity flag fires, but "Sensor offline" is raised once, because no valid reading arrives for over 60 s |
| `off` | No temperature/humidity at all: the dashboard shows **No data** and **Sensor offline** |

The scenario levels follow the thresholds set on the dashboard. With messages every 10 s, `hot` and `humid` take about 6–8 minutes.

> **Restarting the simulator on an old database:** the simulator starts its register again from 1234.6, so every reading is rejected as *register rollback*. Clear the old readings first (Section 10).

Logs are in `logs/`. Stop everything with `bash run.sh stop`.

## 6. Path 2: run with the Raspberry Pi

You need two terminals:

- **Laptop terminal:** WSL2 Ubuntu, in `~/iot-project`.
- **Pi terminal:** on the Pi's own desktop, through Raspberry Pi Connect, or over SSH from the laptop terminal: `ssh <user>@<pi-ip>` (`<user>` is the Pi's user name; `<pi-ip>` is found in step A2).

Every step below says which one to use.

### Part A: set up the Pi (once)

Skip any step that is already done on your Pi.

**A1. Get the code and the Python packages (Pi terminal)**

```bash
sudo apt-get update
sudo apt-get install -y git mosquitto mosquitto-clients python3-picamera2 python3-opencv python3-numpy
cd ~
git clone https://github.com/YongHanWen/iot-project.git      # already have it? cd ~/iot-project && git pull
cd ~/iot-project
python3 -m venv --system-site-packages .venv                  # uses the camera and OpenCV installed above
.venv/bin/pip install "paho-mqtt>=2.1"                        # the agent needs paho-mqtt 2, newer than apt's
.venv/bin/python -c "import picamera2, cv2, numpy, paho.mqtt; print('edge packages OK')"
```

**A2. Let the laptop reach the MQTT broker on the Pi (Pi terminal)**

```bash
printf 'listener 1883 0.0.0.0\nallow_anonymous true\n' | sudo tee /etc/mosquitto/conf.d/lan.conf
sudo systemctl enable --now mosquitto
sudo systemctl restart mosquitto
hostname -I            # the first address is <pi-ip>: write it down
```

`allow_anonymous` is for a local network only. Check from the **laptop terminal**: `mosquitto_pub -h <pi-ip> -t test -m hello` must return without an error.

**A3. Wire and enable the AM2302 / DHT22 (Pi)**

| Wire | Pi pin |
|---|---|
| Red (3.3 V) | pin 1 |
| Black (GND) | pin 6 |
| Yellow (data) | pin 7 (GPIO 4) |

Keep the sensor on a short cable away from the Pi, so the board's heat does not raise the reading. Then, in the Pi terminal (the built-in `dht11` driver also reads the DHT22):

```bash
echo 'dtoverlay=dht11,gpiopin=4' | sudo tee -a /boot/firmware/config.txt
sudo reboot
```

After the reboot:

```bash
cd ~/iot-project && .venv/bin/python edge/env_test.py      # Ctrl+C to stop
```

Breathe on the sensor: the humidity should rise. If no sensor is found, the meter readings still work without it.

**A4. Point the camera at the meter and calibrate (Pi terminal + tablet)**

1. Open the mock digital meter on the tablet. The page is `mock_meter.html` in the repo; the easiest way is to serve it from the Pi. In the Pi terminal:

   ```bash
   cd ~/iot-project && nohup python3 -m http.server 8000 > /dev/null 2>&1 &
   ```

   and on the tablet open `http://<pi-ip>:8000/mock_meter.html`. (Copying the file onto the tablet also works.)
2. Mount the camera 20–30 cm from the tablet, tilted 10–15° so it does not see its own reflection, and fix it in place.
3. Calibrate:

   ```bash
   cd ~/iot-project/edge
   source ../.venv/bin/activate
   python3 calibrate.py              # takes a photo and finds the digits
   ```

4. Check `calibration_check.png`: the red outline must sit around the digits, and the strip at the bottom must show the number on the tablet. To view it on the laptop, in the **laptop terminal**: `scp <user>@<pi-ip>:~/iot-project/edge/calibration_check.png /mnt/c/Users/Public/` and open it from `C:\Users\Public`.

If automatic calibration fails, run `python3 calibrate.py --manual <photo>` from the Pi desktop and click the 4 corners of the digit area. Optional checks: `python3 capture.py --count 5` takes test photos into `photos/`, and `python3 ocr_test.py photos/*.jpg` shows what the OCR reads in each (debug pictures in `debug/`).

Calibration is only a starting point: the agent re-finds the digits in every photo (`tracker.py`), so it follows small shifts, tilt and distance changes. Redo A4 only if the camera or tablet is moved a lot.

### Part B: run the system (every session)

**B1. Tablet.** Open the mock digital meter (A4 step 1; after a Pi reboot, start the `http.server` line again). Set the speed and load you want, e.g. **×60** and **1,200 W**. Keep the screen on.

**B2. Pi terminal: start the edge agent.**

```bash
cd ~/iot-project/edge
source ../.venv/bin/activate
python3 meter_agent.py --host localhost
```

Leave it running. Each round it prints `[edge] #12 01235.1 kWh  votes 4/5  conf 0.927` when a reading is published, or `[edge] skipped (...)` when the photos did not agree; and every 10 s `[env] 24.6 C  61.2 %RH ...` or `[env] no reading this time` for the sensor. The crop of the last published reading is saved as `latest_snapshot.jpg`.

**B3. Laptop terminal: start the backend, without the simulator.**

```bash
cd ~/iot-project
bash run.sh stop                                                  # make sure the simulator is not running
TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend
```

`TIME_SCALE` must equal the speed set on the tablet (×60 here), otherwise the power figure is off by that factor; use `TIME_SCALE=1` for a real meter.

**B4. Check.** Open http://localhost:3000 in the Windows browser. The `edge: online` pill is green, a new reading arrives every 5 s, and the big register shows the same number as the tablet. If not: `tail -20 logs/backend.log` on the laptop, and the agent's output on the Pi (Section 10).

**To stop:** Ctrl+C in the Pi terminal; `bash run.sh stop` in the laptop terminal. Press **Space** on the tablet to pause the mock meter while the backend is off, so the next reading is not rejected as a jump.

### Agent options and start on boot

| Option | Default | Meaning |
|---|---|---|
| `--interval` | 5 | Seconds between readings |
| `--frames` | 5 | Photos per reading |
| `--min-votes` | 3 | Photos that must agree |
| `--min-conf` | 0.8 | Confidence needed per photo |
| `--exposure` | auto | Fixed exposure in µs; try `20000` if an LED display shows stripes |
| `--display-type` | `7SEG_LCD` | Or `7SEG_LED` |
| `--env-interval` | 10 | Seconds between temperature/humidity reads |
| `--no-env` | off | Don't use the sensor |
| `--meter` | `MTR-01` | Meter ID used in the MQTT topics |

To start the agent automatically on boot, and restart it if it crashes (it uses `~/iot-project/.venv`):

```bash
cd ~/iot-project/edge
bash install_service.sh                  # broker on this Pi; add any meter_agent.py options after it
journalctl -u meter-agent -f             # watch its output
sudo systemctl stop meter-agent          # stop it, e.g. before calibrate.py or the tests
```

## 7. The three tests on the real hardware

These three tests check what the simulator cannot: that the real camera reads correctly, how soon a reading reaches the screen, and that the alarms work from real readings. Together they take about **2.5 hours**. Run them in this order: A, B, C. The results go into Table XX of the term report (and the "After" column of Table XVII).

**Before you start:** the one-time setup (Section 4) and Part A of Section 6 must be done. You do not need Path 1. The checklist below starts the backend (B3) for you, and each test says when to start the agent (B2).

**Where to type:** every step says **Pi** (the Pi terminal, in `~/iot-project/edge` with `source ../.venv/bin/activate` done) or **laptop** (the laptop terminal, in `~/iot-project`). Keep one terminal open on each.

### 7.0 Before any test (15 min)

1. **Clocks.** **Pi:** `timedatectl` must show `System clock synchronized: yes`. **Laptop:** in Windows, Settings → Time & language → Date & time → *Sync now* (WSL2 uses the Windows clock). The tests compare Pi timestamps with laptop times.
2. **Tablet.** Turn off auto-lock and set brightness to full: the mock digital meter only counts while its page is visible. Open `mock_meter.html`, choose **LCD** style, **Speed ×60**, **Load 1,200 W**. Do not press *Power spike* or *Glitch* during the tests. At ×60 and 1,200 W the register rises 0.1 kWh every 5 s.
3. **Agent off.** **Pi:** stop the service if it is running (`sudo systemctl stop meter-agent`). For the tests you start the agent by hand, so its log is saved, and the camera must be free for the next step.
4. **Camera.** Fixed mount, no direct light on the tablet. **Pi:** `cd ~/iot-project/edge && source ../.venv/bin/activate && python3 calibrate.py`, then check `calibration_check.png` (A4).
5. **Sensor.** **Pi:** `python3 env_test.py` gives sensible values; stop it with Ctrl+C.
6. **Backend (B3).** **Laptop:** `bash run.sh stop`, then `TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend`. Open http://localhost:3000; `edge: online` turns green once the agent runs.
7. **Budget.** On the dashboard, set the budget limit high (e.g. 1000 kWh) so no alarm fires during Tests A and B.
8. **Clean start.** **Laptop:** clear old meter readings so no rollback rejection carries over:

   ```bash
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
   ```

### 7.1 Test A: 1-hour accuracy run (1.5 h)

**What it shows:** the camera path sends no wrong value over a full hour, with the DHT22 running beside it.

**Pass if:** no wrong value is accepted; the final register on the dashboard equals the tablet; at least 90% of rounds are published (target).

**Steps**

1. **Pi**, in the `edge` folder: note the start time and start the agent (B2), keeping its log:

   ```bash
   date '+%F %T%z'                                              # start time
   python3 meter_agent.py --host localhost 2>&1 | tee ~/testA_edge.log
   ```

   Set a 60-minute timer and leave everything alone. Don't touch the tablet or the camera.

2. After 60 minutes, press **Space** on the tablet to pause the mock meter and write down its value. Wait for the next reading (5 s) and write down the value on the dashboard. They must be equal. Then stop the agent with Ctrl+C and note the end time with `date '+%F %T%z'`.

3. **Pi:** count rounds and sensor reads from the log:

   ```bash
   grep -c '^\[edge\] #'                ~/testA_edge.log   # rounds published
   grep -c '^\[edge\] skipped'          ~/testA_edge.log   # rounds skipped
   grep -c '^\[env\] .*%RH'             ~/testA_edge.log   # sensor reads that worked
   grep -c '^\[env\] no reading'        ~/testA_edge.log   # sensor reads that failed
   ```

   Published % = published / (published + skipped). About 720 rounds and 360 sensor reads are expected in one hour.

4. **Laptop:** summarise the stored readings, using the start and end times from steps 1 and 2:

   ```bash
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db \
     -v start='2026-12-08 14:00+08' -v end='2026-12-08 15:00+08' \
     -f docs/tests/test_a.sql | tee testA_db.txt
   ```

   It prints:

   | Block | What to read from it |
   |---|---|
   | A1 | Valid readings and rejections by reason |
   | A2 | ΔkWh between valid readings: mostly 0.1; 0.2 or 0.3 after skipped rounds |
   | A3 | **Wrong-value check.** At a fixed load the register is a straight line in time. Any valid reading more than 0.15 kWh off the fitted line is *suspect*. `fitted_load_w` should be close to 1,200 W |
   | A4 | The suspect readings, if any. Check each one (e.g. against a video of the tablet); a confirmed one is a wrong value |
   | A5 | Meter readings linked to a temperature/humidity reading |
   | A6 | Temperature/humidity messages stored, valid and rejected, with the mean values |

   The line check catches any wrong digit except a last-digit error of exactly ±0.1 kWh; the final-register check in step 2 and the 5-photo vote cover that case.

5. Optional, for the report's Fig. 5: copy one photo and its debug picture (`python3 capture.py`, then `python3 ocr_test.py photos/<photo>.jpg`).

**Record**

| Measure | Result |
|---|---|
| Rounds published / skipped (published %) | |
| Valid readings / rejected (by reason) | |
| Suspect readings (A3) / confirmed wrong values | |
| Final register: tablet vs dashboard | |
| Sensor reads OK / failed (OK %) | |
| Meter readings linked to the air (A5) | |

### 7.2 Test B: end-to-end delay (30 min)

**What it shows:** how soon a change on the display reaches the dashboard.

**Pass if:** every trial is under 10 s (one 5-s round, plus the photos, processing and network).

**Steps**

1. **Pi:** start the agent again: `python3 meter_agent.py --host localhost`. Resume the mock meter (Space) at ×60, 1,200 W. Leave the agent running through Test C.
2. Put the tablet and the laptop side by side so both displays are in one camera frame. Set the dashboard's chart span to 15 min; the large register at the top is what you time.
3. Film both screens with a phone for about 2 minutes (30 fps or more; landscape).
4. On a laptop, step through the video frame by frame (for example VLC: press **E** to step one frame). For each of 10 changes of the tablet's last digit, write down:
   - *t1*: the first frame where the tablet shows the new value, e.g. `01245.3`;
   - *t2*: the first frame where the dashboard register shows that same value.

   The delay is *t2 − t1*. If the dashboard skips a value (a skipped round), use the next one.
5. Keep one clear frame where both screens show the same value: this is **Fig. 12** of the report.

**Record**

| Trial | Value | t1 (s) | t2 (s) | Delay (s) |
|---|---|---|---|---|
| 1 | | | | |
| … | | | | |
| 10 | | | | |
| **Mean / maximum** | | | | |

### 7.3 Test C: alarms on real readings (30 min)

**What it shows:** the budget alarm and an environment alarm work from the camera and the DHT22, not only from the simulator.

**Pass if:** the budget banner and the `/alarm` message appear on the same reading that crosses the limit (within one 5-s round); the humidity flag appears no later than the second sensor message at or above its limit (20 s); the event closes after the humidity falls back.

#### C1. Budget alarm

1. Keep the agent running. **Laptop:** clear the readings so today's usage starts at 0, and set a small budget:

   ```bash
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
   curl -s -X PUT localhost:3000/api/budget/MTR-01 \
        -H 'content-type: application/json' -d '{"limit_kwh":2,"warn_pct":80}'
   ```

   At 1.2 kWh per minute, the warning (1.6 kWh) comes after about 80 s and the alarm (2.0 kWh) after about 100 s.

2. **Laptop, second terminal:** log the alarm messages, each with the time it arrived:

   ```bash
   mosquitto_sub -h <pi-ip> -t 'ntu/iot/lab/MTR-01/alarm' -v -F '%I %t %p' | tee testC_budget.log
   ```

   The first line can be an old message: alarm messages are retained, so the broker sends the last one at once.

3. Watch the dashboard (or record the screen). Note when the yellow **Approaching budget** banner appears, and when it turns into the red **Budget exceeded** banner.

4. **Laptop:** find the readings that crossed 1.6 and 2.0 kWh:

   ```bash
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "
     SELECT to_char(ts AT TIME ZONE 'Asia/Taipei','HH24:MI:SS') AS time, kwh,
            sum(delta_kwh) OVER (ORDER BY ts) AS used_kwh
     FROM readings WHERE is_valid ORDER BY ts;"
   ```

   Compare the time of the first reading with `used_kwh` ≥ 1.6 (and ≥ 2.0) with the time of the `"state":"warning"` (and `"state":"exceeded"`) line in `testC_budget.log`. The message's own `at` field is the time the backend sent it.

5. **Laptop:** set the budget back: `curl -s -X PUT localhost:3000/api/budget/MTR-01 -H 'content-type: application/json' -d '{"limit_kwh":30,"warn_pct":80}'`.

#### C2. Environment alarm

1. Note the room humidity on the dashboard's environment card. If it is already near 70 %RH, open **Thresholds** on the card and raise the humidity warning and alarm to about 10 and 20 %RH above the room value; put them back afterwards.
2. **Laptop, second terminal:** log the sensor and flag messages, each with the time it arrived:

   ```bash
   mosquitto_sub -h <pi-ip> -t 'ntu/iot/lab/MTR-01/env' -t 'ntu/iot/lab/MTR-01/env_alarm' -v -F '%I %t %p' | tee testC_env.log
   ```

   As above, the first `/env_alarm` line can be an old, retained message.

3. Breathe slowly and steadily on the DHT22 for about 40 s (not one puff: a single spike is filtered out on purpose). Optionally, hold it in a closed hand for a few minutes to try the *Rapid temperature rise* flag (3 °C in 10 min).
4. Stop and let it dry. Watch for the **High humidity** flag on the card and the banner, and for the event to close in **Environment events**.
5. From `testC_env.log`: the time of the first `/env` message at or above the limit, and the time of the first `/env_alarm` message that contains `high_rh`. Check the event's start and end:

   ```bash
   curl -s localhost:3000/api/env-events/MTR-01 | python3 -m json.tool | head -40
   ```

**Record**

| Measure | Result |
|---|---|
| Reading that crossed 80% → yellow banner and `/alarm` message (s) | |
| Reading that crossed 100% → red banner and `/alarm` message (s) | |
| First `/env` at or above the humidity limit → `high_rh` flag (s) | |
| Event closed after the humidity fell back (time) | |

### 7.4 After the tests

1. Put the budget limit and any changed thresholds back.
2. **Pi:** stop the agent (Ctrl+C) and, if you use it, start the service again: `sudo systemctl start meter-agent`.
3. Copy the three *Record* tables into the term report: Table XX (results), Table XVII ("Delay from display to screen", "Wrong values entering the record", "Time to notice an 80% budget crossing"), the abstract's results sentence, and the confirmation in the conclusion. Add the Test B frame as Fig. 12.

## 8. Tests already passed with the simulator

From 9 Nov to 5 Dec 2026 the software path was verified with the simulator (Table XVIII of the report). Every row can be repeated with the commands in Section 5.

| # | Test | Result |
|---|---|---|
| V1 | Services and endpoints | Mosquitto and PostgreSQL running; `/api/health` returns `{"ok":true,"mqtt":true}`; dashboard served |
| V2 | Simulator → MQTT → database | A row every 5 s, e.g. `01235.1`, Δ 0.100 kWh, confidence 0.927 |
| V3 | Windowed power | Steady 1,319.8–1,439.8 W (before the fix it flipped between 0 and 1,200 W) |
| V4 | Reject misreads | Injected `81236.7` (confidence 0.95) rejected as an implausible jump; simulated misreads with confidence 0.58–0.69 rejected as low OCR confidence |
| V5 | Budget states | 80% → `warning` with a retained alarm message; over 100% → `exceeded`, red banner |
| V6 | Pi to laptop over Wi-Fi | Readings published on the Pi stored by the laptop |
| V7 | Backend restart | 5 readings sent while the backend was down arrived on restart, each with the right ΔkWh |
| V8 | Repeated message | Stored once |
| V9 | Readings linked to the air | 74 of 75 readings linked (the first came before the first sensor message) |
| V10 | No internet | Dashboard loads and draws every chart offline |
| V11 | Unit tests | All 6 tests of the environment rules pass (`cd backend && node --test`) |
| V12 | `hot` scenario | Rapid rise, warning at 35 °C, alarm at 40 °C, step-down at 38.5 °C; all 4 events closed |
| V13 | `humid` scenario | Warning at 70 %RH, alarm at 80 %RH, condensation warning at a 2.9 °C margin; events closed at 60 %RH |
| V14 | `fault` scenario | 6 bad messages rejected with the right reason; duplicate ignored; "Sensor offline" once after 63 s |
| V15 | `off` scenario | "Sensor offline" and "No data" after 60 s |

The OCR was also run on synthetic photos of the mock meter (tilt, blur, noise, uneven light, glare). It read every clean and distorted photo correctly, and when it could not read a digit it reported low confidence instead of a value.

## 9. Reference

### MQTT topics

| Topic | From → to | Content |
|---|---|---|
| `ntu/iot/lab/<meter>/reading` | Pi → backend | `{meter_id, ts, raw_text, kwh, confidence, display_type, fw, seq, votes, roi}` every 5 s, QoS 1. The simulator sends the same without `votes` and `roi` |
| `ntu/iot/lab/<meter>/env` | Pi → backend | `{meter_id, ts, temp_c, rh, dew_point_c, sensor, seq}` every 10 s, QoS 1 |
| `ntu/iot/lab/<meter>/status` | Pi → all | `online` / `offline` (retained, Last Will) |
| `ntu/iot/lab/<meter>/alarm` | backend → all | Budget state change (retained) |
| `ntu/iot/lab/<meter>/env_alarm` | backend → all | Active environment flags (retained) |

### What the backend checks

**Meter readings.** A reading is rejected, stored with a reason, and kept out of the energy totals if:

1. the display text could not be parsed;
2. the OCR confidence is below `MIN_CONFIDENCE`;
3. the value is lower than the last valid reading (the register cannot go backwards);
4. the value jumped by more than `MAX_DELTA_KWH` in one reading.

**Energy and power.** ΔkWh is the difference from the last valid reading. Power is averaged over the last `POWER_WINDOW` valid readings, and stays empty until there are that many, so a start never shows a false 0 W.

**Delivery.** The backend keeps a persistent MQTT session, so the broker holds readings sent while the laptop is asleep or restarting and delivers them when it reconnects. Messages are handled one at a time, in order. A message that arrives twice (same meter, timestamp and `seq`) is stored once.

**Linked environment.** Each meter reading, valid or rejected, is linked to the temperature/humidity reading closest in time (`readings.env_id`). The view `readings_with_env` joins the two for analysis, and the dashboard's readings table shows the linked air temperature and humidity.

**Budget.** The backend adds up ΔkWh since the start of the day or month (`BUDGET_TZ`). It warns at a set percentage (default 80%) and alarms at 100%. The limit and the warning percentage can be changed from the dashboard.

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

The full rules are in `docs/env_feature.md`.

### Database

| Table | Holds |
|---|---|
| `meters` | One row per meter; unknown meters are registered automatically |
| `readings` | Meter readings, valid and rejected (with `reject_reason`), `seq`, `env_id` |
| `budgets` | One budget per meter: period, limit, warning % |
| `env_readings` | Temperature/humidity, valid and rejected |
| `env_events` | One row per flag episode, raised to cleared |
| `env_limits` | Flag limits, editable from the dashboard |
| `readings_with_env` (view) | Each meter reading with the air at that moment |

### Backend settings

Set these as environment variables before `node server.js` (or before `bash run.sh`).

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | 3000 | Dashboard and API port |
| `MQTT_URL` | `mqtt://localhost:1883` | MQTT broker |
| `DATABASE_URL` | `postgres://meter:meter_pass@localhost:5432/meters_db` | PostgreSQL |
| `MIN_CONFIDENCE` | 0.8 | Reject OCR reads below this |
| `MAX_DELTA_KWH` | 1.0 | Reject larger jumps per reading |
| `SIM_TIME_SCALE` | 1 | Speed of the meter (set by `run.sh` from `TIME_SCALE`); must match the mock meter or simulator |
| `POWER_WINDOW` | 6 | Readings averaged for the power estimate |
| `BUDGET_TZ` | `Asia/Taipei` | Time zone for the start of the budget day or month |
| `ENV_OFFLINE_SEC` | 60 | No valid environment data for this long → sensor offline, card shows No data |
| `ENV_MAX_STEP_C` / `ENV_MAX_STEP_RH` | 5 / 15 | Larger step from the previous valid reading → implausible step |
| `ENV_STEP_WINDOW_S` | 90 | Step check only against a previous reading at most this old |
| `ENV_HYST_C` / `ENV_HYST_RH` | 0.5 / 2 | Hysteresis for clearing or stepping down a flag |
| `READING_GAP_SEC` | 60 | No meter reading for this long (in humid air) → meter may be fogged |
| `ENV_STUCK_MIN` | 30 | Identical environment values for this long → sensor stuck |
| `ENV_JOIN_SEC` | 30 | Link each meter reading to the temperature/humidity reading closest in time, at most this far apart |

### REST API

| Method | Path | Returns / does |
|---|---|---|
| GET | `/api/meters` | All meters |
| GET | `/api/readings/:meter` | Latest meter readings (`?limit=N`), or the last M minutes (`?minutes=M`) |
| GET | `/api/budget/:meter` | Budget status |
| PUT | `/api/budget/:meter` | Change the budget: `{"limit_kwh": 30, "warn_pct": 80, "period": "daily"}` |
| GET | `/api/env/:meter` | Valid environment readings (`?limit=N` or `?minutes=M`), active flags, limits, `stale`, `last_seen` and the last 10 rejected messages |
| GET | `/api/env-events/:meter` | Environment event log |
| PUT | `/api/env-limits/:meter` | Change the environment limits (flags are re-checked at once) |
| GET | `/api/analysis/env-rejections/:meter?hours=24` | OCR rejection rate per 2 °C temperature band and per dew-point-margin band, each with a 95% (Wilson) interval |
| GET | `/api/health` | Database and MQTT status |

The dashboard also receives live updates over Socket.IO: `reading`, `budget`, `alarm`, `edge_status`, `env`, `env_flags`, `env_limits`, `env_stale` and `env_rejected`. All charts share one time span (15 min, 1 h or 24 h) and one time axis, so events line up across charts.

### Unit tests

```bash
cd backend && node --test
```

Covers the dew point, humidity 0, every sensor validation rule, spike vs real rise, the event state machine with hysteresis, and the Wilson interval.

### Dashboard styles

The dashboard's CSS (`backend/public/vendor/tailwind.css`) is built from the Tailwind classes used in `index.html`. If you add new classes, rebuild it:

```bash
npx tailwindcss@3.4.16 -o backend/public/vendor/tailwind.css --content backend/public/index.html --minify
```

## 10. Day to day and troubleshooting

- **The Pi's address changed.** It can change when it rejoins Wi-Fi. Check it with `hostname -I` and use the new one in `MQTT_URL` and `ssh`.
- **The camera is busy.** Only one program can use it. Stop the agent (or `sudo systemctl stop meter-agent`) before `capture.py`, `calibrate.py` or `ocr_test.py`.
- **Every reading is rejected as *register rollback* or *implausible jump*.** The register on the meter went backwards or jumped compared with the last stored value. With the mock meter this happens if the page is reset, or kept running while the backend is off; with the simulator, after a restart. Pause the mock meter (Space) when you stop the backend, or clear the old readings (energy totals restart from 0; temperature/humidity data is kept):

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

- **Readings jump about or appear twice.** The simulator and the Pi are both publishing to `MTR-01`. Run `bash run.sh stop` and start only the backend.
- **The power figure is 60× too high or too low.** `TIME_SCALE` on the backend does not match the mock meter's speed.
- **Many skipped rounds.** Check `latest_snapshot.jpg` and the debug pictures from `ocr_test.py`: glare, a dim tablet, or a moved camera. Re-run `calibrate.py`; for an LED display try `--exposure 20000`.
- **No temperature/humidity.** Run `python3 edge/env_test.py`; it says what to check (overlay line, reboot, wiring).

## 11. Known limits and future work

**Known limits**

- A misread that passes all four backend rules (high confidence, small upward step) becomes the new baseline, and correct readings after it are rejected as rollback until the real value catches up.
- So far the OCR has been tested only on synthetic photos; Tests A–C are the first measurements with the real camera.
- All tests use the mock digital meter on a tablet. A real LCD behind glass adds glare, and a multiplexed LED display can flicker.
- The database password is in `setup.sh` and the default `DATABASE_URL`. Change it before sharing a deployment.

**Future work**

- 24-hour unattended run (CPU temperature, memory, skipped rounds over time) and fault drills: Wi-Fi off, Pi reboot with start on boot, sensor unplugged.
- Test whether temperature and humidity explain OCR rejections: runs with the air-conditioning on and off, `/api/analysis/env-rejections`, and tuning the 3 °C condensation margin with site data.
- Fit hourly energy against temperature on a real load that includes cooling.
- Real meters: LCD behind glass and multiplexed LED, with a light hood and a fixed exposure.
- Publish the photo crop of every reading and show it on the dashboard.
- Hold a reading that disagrees with the trend until later readings confirm it; handle register rollover at 99999.9.
- Electricity cost and an end-of-period forecast on the budget card.
- More meters (meter selector on the dashboard) and an industrial gateway in place of the Pi.

## 12. Team

Zi Xian Liew and Han Wen Yong

Instructors: Prof. Alexander (Alex) I-Chi Lai (National Taiwan University) and Prof. Shu-Han Liao (Tamkang University)

Industry mentor: Maverick Liu, Product Development Manager, NEXCOM International Co., Ltd.
