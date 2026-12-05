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

**Why WSL2 Ubuntu?** It is not required. The backend is plain Node.js and PostgreSQL, which also run directly on Windows. We use WSL2 (Ubuntu inside Windows) because `setup.sh` and `run.sh` are bash scripts for Ubuntu, so the whole setup is one command, and every laptop command in this README is written for that terminal. If you would rather not use WSL2, follow 4.4 instead.

### 4.1 Open the Ubuntu terminal

1. Press the **Windows** key, type **Ubuntu**, and open it (or open **Windows Terminal** and choose **Ubuntu** from the **⌄** menu next to the tabs). A black window with a prompt like `user@LAPTOP-XXXX:~$` is the **laptop terminal** used everywhere below.
2. **No Ubuntu yet?** Open **PowerShell as administrator** (right-click Start → *Terminal (Admin)*), run `wsl --install -d Ubuntu`, restart the laptop, open Ubuntu, and choose a user name and password when asked.
3. **Forgot the Ubuntu password** (needed for `sudo`)? In PowerShell: `wsl -u root`, then `passwd <your-ubuntu-user-name>`, type the new password twice, then `exit`.
4. A **second laptop terminal**, when a step asks for one: in Windows Terminal click **+** (or **⌄ → Ubuntu**) for a new tab.

When you type a password in the terminal nothing appears on screen; that is normal. Type it and press Enter.

### 4.2 Get the code

In the laptop terminal:

```bash
sudo apt-get update && sudo apt-get install -y git
cd ~
git clone https://github.com/YongHanWen/iot-project.git
cd iot-project
```

Already have the folder? Update it instead: `cd ~/iot-project && git pull`.

Every later laptop command in this README is run from `~/iot-project`. If you open a new terminal, type `cd ~/iot-project` first.

### 4.3 Install everything

Still in `~/iot-project`:

```bash
sudo bash setup.sh   # installs Node.js, PostgreSQL, Mosquitto (+ clients), Python venv; creates the database
```

It takes a few minutes. It is done when the last line says `Setup complete: mosquitto=active postgresql=active`. Messages such as `NOTICE: ... does not exist, skipping` are normal. `run.sh` installs the backend's Node packages the first time it runs. It is safe to run `setup.sh` again later.

**Next: [What to do after setup](#what-to-do-after-setup).**

### 4.4 Alternative: Windows Command Prompt, without WSL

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
2. **Put the hardware together and set up the Raspberry Pi, once:** Section 6, Part 0 (camera, sensor, power, hotspot) and Part A (login, software, broker, sensor driver, tablet page, calibration).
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

This section goes in order: **Part 0** puts the hardware together, **Part A** sets up the Pi once, **Part B** is what you do every session. Skip any step that is already done.

You will use two terminals:

- **Laptop terminal:** Ubuntu (WSL2), in `~/iot-project` (Section 4.1).
- **Pi terminal:** a terminal running on the Pi. Either open it on the Pi's own desktop, or log in from the laptop terminal with `ssh` (step A0.4). Through Raspberry Pi Connect also works.

Every step says which one to use.

### Part 0: hardware (once, with the Pi switched off)

**0.1 What you need**

| Item | Note |
|---|---|
| Raspberry Pi 4 | |
| microSD card (32 GB) with Raspberry Pi OS | Bookworm. If you write a new card with **Raspberry Pi Imager**, open *Edit settings* (OS customisation) and set a user name and password, your **phone hotspot's** Wi-Fi name and password, and, on the *Services* tab, **Enable SSH**. |
| Pi power supply: USB-C, 5 V 3 A | The official Raspberry Pi supply. See 0.4 about powering from the laptop. |
| Pi Camera Module (v1, OV5647) with its ribbon cable | |
| AM2302 / DHT22 module and 3 female–female jumper wires | The 3-pin module, which has its pull-up resistor built in |
| Camera mount | Clamp or stand that holds the camera 20–30 cm from the tablet |
| Tablet | Shows the mock digital meter |
| Laptop | Backend, database, dashboard (Section 4) |
| Phone with a Wi-Fi hotspot | The network for all three devices; see 0.5 |

**0.2 Connect the camera**

1. Make sure the Pi is unplugged.
2. Find the camera connector on the Pi 4: the narrow slot labelled **CAMERA**, between the micro-HDMI ports and the black audio jack.
3. Gently pull the connector's plastic clip up (about 1–2 mm; it stays attached).
4. Push the ribbon cable in, straight and all the way, with the **silver contacts facing the HDMI ports** (the blue strip faces the audio jack).
5. Push the clip back down. Tug the cable lightly: it should not move.
6. The other end is usually already plugged into the camera. If not, open its clip the same way and insert the cable with the silver contacts facing the camera's circuit board.

**0.3 Connect the DHT22**

With the Pi still unplugged, connect the three wires to the 40-pin header (the double row of pins along one long edge). The header has an **inner row** (closer to the middle of the board: pins 1, 3, 5, 7, …) and an **outer row** (along the board's edge: pins 2, 4, 6, …). **Pin 1** is on the inner row at the end **farthest from the USB ports**; on the underside of the board its solder pad is square.

| Sensor wire | Pi pin | Where |
|---|---|---|
| Red / **+** / VCC (3.3 V) | pin 1 | inner row, 1st pin from the end farthest from the USB ports |
| Yellow / **out** / data | pin 7 | inner row, 4th pin (GPIO 4) |
| Black / **−** / GND | pin 6 | outer row, 3rd pin |

Check the labels printed on your module: the order of its pins may differ from the wire colours. Keep the sensor on the wires a few centimetres away from the Pi, so the board's heat does not raise the reading.

**0.4 Power**

Plug the Pi's own USB-C power supply into the Pi and into a wall socket. The red light comes on and the Pi starts.

> **Powering from the laptop's USB port is not recommended.** A Pi 4 with a camera needs 5 V at up to 3 A; most laptop USB ports give far less, and the Pi then slows down, drops the camera, or corrupts the SD card. If you must, use a laptop USB-C port with USB Power Delivery and check on the Pi (step A0) that `vcgencmd get_throttled` prints `throttled=0x0`; anything else means the power is too weak.
>
> The laptop and the Pi do **not** need a cable between them: they talk over Wi-Fi (0.5).

**0.5 Network: one phone hotspot for all three devices**

Turn on the phone's hotspot and connect the **laptop**, the **Pi** and the **tablet** to it. We use a hotspot because the campus Wi-Fi blocks traffic between devices, so the laptop could not reach the Pi. The hotspot also gives the Pi internet access (for `apt-get` and the clock).

- Laptop and tablet: pick the hotspot in their Wi-Fi settings.
- Pi: if you set the hotspot in Raspberry Pi Imager (0.1), it joins by itself. Otherwise see A0.2.

### Part A: set up the Pi (once)

**A0. First login and the Pi's address**

1. **Wait** about a minute after powering on.
2. **Join the hotspot, if the Pi has not.** With a monitor, keyboard and mouse on the Pi: click the Wi-Fi icon at the top right of the desktop and pick the hotspot. Without a desktop, in a Pi terminal: `sudo nmcli dev wifi connect "<hotspot name>" password "<hotspot password>"`.
3. **Find the Pi's IP address** (`<pi-ip>` everywhere below). Any one of these:
   - on the phone, in the hotspot settings, under *Connected devices*;
   - in a Pi terminal: `hostname -I` (the first address, e.g. `172.20.10.4`);
   - in Windows (Command Prompt, not Ubuntu): `ping -4 raspberrypi.local`, using your Pi's host name if you changed it.

   The address can change each time the Pi rejoins the hotspot, so check it again at the start of every session.
4. **Log in from the laptop.** In the laptop terminal:

   ```bash
   ssh <user>@<pi-ip>          # <user> is the Pi's user name, e.g. pi
   ```

   The first time, type `yes` to trust the Pi, then the Pi's password. The prompt changes to something like `pi@raspberrypi:~ $`: this tab is now the **Pi terminal**. Type `exit` to leave. If you get `Connection refused`, turn SSH on from the Pi's desktop: `sudo raspi-config` → *Interface Options* → *SSH* → *Yes* (or `sudo systemctl enable --now ssh`).
5. **Check the power and the clock** (Pi terminal):

   ```bash
   vcgencmd get_throttled      # must print throttled=0x0
   timedatectl                 # must show "System clock synchronized: yes" (needs the hotspot's internet)
   ```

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

The last line must print `edge packages OK`.

**A2. Let the laptop reach the MQTT broker on the Pi (Pi terminal)**

The broker (Mosquitto) runs on the Pi. By default it only accepts connections from the Pi itself; this allows the laptop too:

```bash
printf 'listener 1883 0.0.0.0\nallow_anonymous true\n' | sudo tee /etc/mosquitto/conf.d/lan.conf
sudo systemctl enable --now mosquitto
sudo systemctl restart mosquitto
```

`allow_anonymous` is for a private network such as your hotspot only. Check from the **laptop terminal**, using the address only (no `user@` in front; that is only for `ssh` and `scp`):

```bash
mosquitto_pub -h <pi-ip> -t test -m hello && echo "broker reachable"     # e.g. -h 172.20.10.4
```

`Lookup error` means the address is mistyped (for example with `user@` in front); `Connection refused` means A2 was not applied on the Pi; a long wait then `timed out` means the laptop and Pi are not on the same network.

**A3. Turn on the DHT22 driver (Pi terminal)**

Raspberry Pi OS has a built-in driver for this sensor family (`dht11`, which also reads the DHT22). It is turned on with one line in the Pi's boot settings file, `/boot/firmware/config.txt`.

1. Check whether the line is already there:

   ```bash
   grep dht11 /boot/firmware/config.txt
   ```

   - It prints `dtoverlay=dht11,gpiopin=4`: already done, go to step 4.
   - It prints nothing: go to step 2.
   - `No such file or directory`: an older Raspberry Pi OS; use `/boot/config.txt` instead in the commands below.
2. Add the line to the end of the file (run this **once**; `-a` adds without deleting anything; it asks for the Pi's password):

   ```bash
   echo 'dtoverlay=dht11,gpiopin=4' | sudo tee -a /boot/firmware/config.txt
   tail -3 /boot/firmware/config.txt      # the last line must be dtoverlay=dht11,gpiopin=4
   ```

   Or by hand: `sudo nano /boot/firmware/config.txt`, arrow keys to the very bottom, type the line on a new line, **Ctrl+O**, **Enter** to save, **Ctrl+X** to exit.
3. Restart the Pi:

   ```bash
   sudo reboot
   ```

   An SSH session drops. Wait about a minute and log in again (A0.4).
4. Check the sensor:

   ```bash
   cd ~/iot-project && .venv/bin/python edge/env_test.py      # Ctrl+C to stop
   ```

   It prints `sensor found at ...`, then temperature and humidity every 3 s. Breathe on the sensor: the humidity rises within a few seconds.

   - `Sensor driver not found`: the line is missing, the Pi was not restarted, or a wire is on the wrong pin (switch off and check 0.3).
   - Found, but often no reading: a few misses are normal (the program retries); constant misses usually mean a loose data wire.

   The meter readings still work without the sensor.

**A4. Check the camera (Pi terminal)**

```bash
rpicam-hello --list-cameras        # older OS: libcamera-hello --list-cameras
```

It must list one camera (`ov5647`). `No cameras available` means the ribbon cable is loose or the wrong way round: switch off and redo 0.2.

**A5. Show the mock digital meter on the tablet**

The page is `mock_meter.html` in the repo. The easiest way to open it on the tablet is to let the Pi serve it:

1. Pi terminal:

   ```bash
   cd ~/iot-project && nohup python3 -m http.server 8000 > /dev/null 2>&1 &
   ```

2. On the tablet (on the hotspot), open the browser at `http://<pi-ip>:8000/mock_meter.html`.
3. Below the meter are its controls. It starts in **LCD** style (the button offers *Switch to LED*). Choose the **Speed** (×60 for the tests) and set the **Load** slider (1,200 W for the tests). Then tap **Camera mode**: the page goes full screen, hides the controls, enlarges the meter and, where the browser allows, keeps the screen on. In camera mode, **tap the screen** to show *Pause*, *Full screen* and *Exit camera mode* for a few seconds. The page remembers its value, speed and load if reloaded.

   **If the browser bars stay visible** (an iPhone, or an older iPad): open the page in Safari, tap **Share → Add to Home Screen**, and open it from the new icon; it then runs with no browser bars. On Android, use Chrome. (With a keyboard: **C** camera mode, **F** full screen, **H** hide controls, **Space** pause.)
4. Turn off the tablet's auto-lock and set the brightness high: the meter only counts while its page is on screen. Camera mode tries to keep the screen on, but a page served over plain `http://` from the Pi is usually not allowed to, so turn auto-lock off anyway.

(Copying `mock_meter.html` onto the tablet and opening it there also works.)

**A6. Mount the camera and calibrate (Pi terminal + tablet)**

1. Fix the camera 20–30 cm in front of the tablet, tilted 10–15° to one side so it does not see its own reflection. Avoid lamps or windows reflecting in the tablet. Nothing should move after this.
2. Calibrate:

   ```bash
   cd ~/iot-project/edge
   source ../.venv/bin/activate      # the prompt now starts with (.venv)
   python3 calibrate.py              # takes a photo and finds the digits
   ```

3. **Wait for it to finish; do not press Ctrl+C.** After `took a new photo: calibration_photo.jpg` it searches the photo for the digits. This usually takes a few seconds, but can take a minute or more on a Pi 4 when the digits are hard to find. Stopping it with Ctrl+C saves no check picture. It ends with one of these:
   - **Success:** `saved calibration.json  (reads 01234.5, confidence ...)`. The number must match the tablet.
   - **Failure:** `Automatic calibration failed: ...`, with tips on what to fix (whole row of digits in view, sharp, no glare, LCD style).

   The pictures it leaves in `~/iot-project/edge`:

   | File | When | What it shows |
   |---|---|---|
   | `calibration_photo.jpg` | Always, as soon as the photo is taken | What the camera sees |
   | `calibration_check.png` | Only on success | The photo with a red outline around the digits, and what the OCR read |
   | `calibration_debug.png` | Only on failure | Blue = what it took for the display, red = where it placed the digits |

   Check what is there with `ls calibration_*` (Pi terminal).
4. Look at the pictures on the laptop. Use a terminal **on the laptop**, not the tab logged in to the Pi (that one's prompt shows the Pi's user and host name, e.g. `pi@raspberrypi`). Either of these:

   - **Windows PowerShell** (e.g. Windows Terminal's default **+** tab, prompt `PS C:\Users\...>`):

     ```powershell
     scp "<user>@<pi-ip>:~/iot-project/edge/calibration_*" $HOME\Downloads\
     explorer $HOME\Downloads
     ```

   - **Ubuntu (WSL2)** (Windows Terminal **⌄ → Ubuntu**, prompt `user@LAPTOP-...`):

     ```bash
     cd ~/iot-project
     scp '<user>@<pi-ip>:~/iot-project/edge/calibration_*' .
     explorer.exe .
     ```

   `scp` copies the pictures from the Pi (it asks for the Pi's password) and the second line opens the folder in File Explorer; double-click a picture to view it. `/mnt/c/...` paths only work in Ubuntu, not in PowerShell. In `calibration_check.png`, the red outline must hug the 6 digits, and the strip at the bottom must show the number on the tablet. `No such file` means that picture was not made: see the table above.

**Manual mode**, if automatic calibration keeps failing: on the Pi's own desktop (or Raspberry Pi Connect screen sharing), in a terminal, run `python3 calibrate.py --manual calibration_photo.jpg` and click the 4 corners of the digit area (top-left of the first digit, top-right of the last, bottom-right of the last, bottom-left of the first), then press **s** to save. Optional checks: `python3 capture.py --count 5` takes test photos into `photos/`, and `python3 ocr_test.py photos/*.jpg` shows what the OCR reads in each (debug pictures in `debug/`).

Calibration is only a starting point: the agent re-finds the digits in every photo (`tracker.py`), so it follows small shifts. Redo A6 only if the camera or tablet is moved a lot.

### Part B: run the system (every session)

**B0. Power and network**

1. Turn on the phone hotspot. Connect the laptop and the tablet to it.
2. Plug in the Pi's power supply and wait about a minute.
3. Find `<pi-ip>` (A0.3; it may have changed) and log in from the laptop: `ssh <user>@<pi-ip>`. This tab is the Pi terminal.
4. Open a second laptop tab for the laptop terminal and `cd ~/iot-project`.

**B1. Tablet.** Pi terminal: start the page server if the Pi was restarted (A5 step 1). Open `http://<pi-ip>:8000/mock_meter.html` on the tablet; check the speed and load (e.g. ×60, 1,200 W); keep the screen on.

**B2. Pi terminal: start the edge agent.**

```bash
cd ~/iot-project/edge
source ../.venv/bin/activate
python3 meter_agent.py --host localhost
```

Leave it running. It first prints `[edge] camera ready, publishing to ...`. Then each round it prints `[edge] #12 01235.1 kWh  votes 4/5  conf 0.927` when a reading is published, or `[edge] skipped (...)` when the photos did not agree; and every 10 s `[env] 24.6 C  61.2 %RH ...` or `[env] no reading this time`. The crop of the last published reading is saved as `latest_snapshot.jpg`.

**B3. Laptop terminal: start the backend, without the simulator.**

```bash
cd ~/iot-project
bash run.sh stop                                                  # make sure the simulator is not running
TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend
```

Replace `<pi-ip>` with the real address, e.g. `MQTT_URL=mqtt://172.20.10.4:1883`. `TIME_SCALE` must equal the speed set on the tablet (×60 here), otherwise the power figure is off by that factor; use `TIME_SCALE=1` for a real meter.

**B4. Check.** Open http://localhost:3000 in Chrome on the laptop. The `edge: online` pill is green, a new reading arrives every 5 s, and the big register shows the same number as the tablet. If not:

- readings arrive but the readings table says *register rollback* or *implausible jump*: the database still holds readings from an earlier session with a different meter value. Clear them in the laptop terminal, and the next reading starts a fresh total:

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

- laptop terminal: `tail -20 logs/backend.log` (it must say it connected to MQTT);
- Pi terminal: is the agent printing `[edge] #...` lines?
- Section 10 lists common problems.

**To stop:** Ctrl+C in the Pi terminal (stops the agent); `bash run.sh stop` in the laptop terminal (stops the backend). Pause the mock meter while the backend is off (in camera mode tap the screen, then **Pause**), so the next reading is not rejected as a jump. Shut the Pi down with `sudo shutdown now` and wait for the green light to stop blinking before unplugging it.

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

1. **Power and network (B0).** Hotspot on; laptop, tablet and Pi on it; Pi powered; you are logged in to the Pi (`ssh <user>@<pi-ip>`) in one tab and have a laptop tab in `~/iot-project`.
2. **Clocks.** **Pi:** `timedatectl` must show `System clock synchronized: yes`. **Laptop:** in Windows, Settings → Time & language → Date & time → *Sync now* (WSL2 uses the Windows clock). The tests compare Pi timestamps with laptop times.
3. **Tablet (A5).** Open `http://<pi-ip>:8000/mock_meter.html` (start the page server on the Pi first if the Pi was restarted). Choose **LCD** style, **Speed ×60**, **Load 1,200 W**, then tap **Camera mode** (tap the screen any time to get *Pause* and *Exit*). Auto-lock off, brightness high: the meter only counts while its page is on screen. Do not tap *Power spike* or *Glitch* during the tests. At ×60 and 1,200 W the register rises 0.1 kWh every 5 s.
4. **Agent off.** **Pi:** stop the service if it is running (`sudo systemctl stop meter-agent`). For the tests you start the agent by hand, so its log is saved, and the camera must be free for the next step.
5. **Camera.** Fixed mount, no direct light on the tablet. **Pi:** `cd ~/iot-project/edge && source ../.venv/bin/activate && python3 calibrate.py`, then check `calibration_check.png` (A6).
6. **Sensor.** **Pi:** `python3 env_test.py` gives sensible values; stop it with Ctrl+C.
7. **Backend (B3).** **Laptop:** `bash run.sh stop`, then `TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend`. Open http://localhost:3000; `edge: online` turns green once the agent runs.
8. **Budget.** On the dashboard, set the budget limit high (e.g. 1000 kWh) so no alarm fires during Tests A and B.
9. **Clean start.** **Laptop:** clear old meter readings so no rollback rejection carries over (Test A step 3 does this again just before its run, and Test C1 before its run):

   ```bash
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
   ```

### 7.1 Test A: 1-hour accuracy run (1.5 h)

**What it shows:** the camera path sends no wrong value over a full hour, with the DHT22 running beside it.

**Pass if:** no wrong value is accepted; the final register on the dashboard equals the tablet; at least 90% of rounds are published (target).

**Steps.** Each step says where to type. Leave the backend (B3) running in the laptop tab the whole time.

1. **Pi tab: stop the agent if it is already running.** If the Pi tab is scrolling `[edge] #... kWh` and `[env] ...` lines, the agent from B2 is running. It has to be restarted so that this hour's log is saved to a file. Press **Ctrl+C** in that tab and wait for the prompt to come back:

   ```
   (.venv) <user>@<pi-name>:~/iot-project/edge $
   ```

   (The tab is busy while the agent runs; you cannot type other commands in it. If you need the Pi for something else during the hour, open a new tab and `ssh` in again.)

2. **Tablet:** check the mock meter is running (not paused) at **×60** and **1,200 W**, in **Camera mode**.

3. **Laptop tab: clear the old meter readings and save the start time.** This makes the database hold only this test's readings:

   ```bash
   cd ~/iot-project
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
   date '+%F %T%z' | tee ~/testA_start.txt
   ```

   The first command prints `TRUNCATE TABLE`; the second prints the start time and saves it.

4. **Pi tab: start the agent and save its output to a file** (still in `~/iot-project/edge` with `(.venv)` showing):

   ```bash
   python3 meter_agent.py --host localhost 2>&1 | tee -i ~/testA_edge.log
   ```

   It prints the same `[edge]` and `[env]` lines as before; they are now also saved in `~/testA_edge.log`. Check the dashboard: a new reading every 5 s.

5. **Wait 60 minutes.** Set a timer and leave everything alone. Don't touch the tablet or the camera.

6. **After 60 minutes, end the run:**
   1. **Laptop tab:** save the end time:

      ```bash
      date '+%F %T%z' | tee ~/testA_end.txt
      ```

   2. **Tablet, right away:** tap the screen, then **Pause**. Write down the meter's value.
   3. Wait 10 s. Write down the value on the dashboard's big register. **They must be equal.**
   4. **Pi tab:** press **Ctrl+C** to stop the agent.

7. **Pi tab: count rounds and sensor reads from the log:**

   ```bash
   grep -c '^\[edge\] #'          ~/testA_edge.log   # rounds published
   grep -c '^\[edge\] skipped'    ~/testA_edge.log   # rounds skipped
   grep -c '^\[env\] .*%RH'       ~/testA_edge.log   # sensor reads that worked
   grep -c '^\[env\] no reading'  ~/testA_edge.log   # sensor reads that failed
   ```

   Published % = published / (published + skipped). About 720 rounds and 360 sensor reads are expected in one hour.

8. **Laptop tab: summarise the stored readings** between the saved start and end times:

   ```bash
   cd ~/iot-project
   PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db \
     -v start="$(cat ~/testA_start.txt)" -v end="$(cat ~/testA_end.txt)" \
     -f docs/tests/test_a.sql | tee testA_db.txt
   ```

   It prints six short tables and saves them in `testA_db.txt`:

   | Query | What to read from it |
   |---|---|
   | Q1 | Valid readings and rejections by reason |
   | Q2 | ΔkWh between valid readings: mostly 0.1; 0.2 or 0.3 after skipped rounds |
   | Q3 | **Wrong-value check.** At a fixed load the register is a straight line in time. Any valid reading more than 0.15 kWh off the fitted line is *suspect*. `fitted_load_w` should be close to 1,200 W |
   | Q4 | The suspect readings, if any. Check each one (e.g. against a video of the tablet); a confirmed one is a wrong value |
   | Q5 | Meter readings linked to a temperature/humidity reading |
   | Q6 | Temperature/humidity messages stored, valid and rejected, with the mean values |

   The line check catches any wrong digit except a last-digit error of exactly ±0.1 kWh; the final-register check in step 6 and the 5-photo vote cover that case.

9. **Keep the evidence.** Copy the two files to Windows for the report. From the laptop tab:

   ```bash
   scp '<user>@<pi-ip>:~/testA_edge.log' ~/iot-project/
   explorer.exe .
   ```

   (`testA_db.txt` is already in `~/iot-project`.)

**Record**

| Measure | Result |
|---|---|
| Rounds published / skipped (published %) | |
| Valid readings / rejected (by reason) | |
| Suspect readings (Q3) / confirmed wrong values | |
| Final register: tablet vs dashboard | |
| Sensor reads OK / failed (OK %) | |
| Meter readings linked to the air (Q5) | |

### 7.2 Test B: end-to-end delay (30 min)

**What it shows:** how soon a change on the display reaches the dashboard.

**Pass if:** every trial is under 10 s (one 5-s round, plus the photos, processing and network).

**Steps**

1. **Pi:** start the agent again: `python3 meter_agent.py --host localhost`. Resume the mock meter (tap the screen, then **Resume**) at ×60, 1,200 W. Leave the agent running through Test C.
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

- **The Pi's address changed.** It can change each time the Pi rejoins the hotspot. Find it again (A0.3) and use the new one in `ssh` and `MQTT_URL`. On `ssh`, a warning that the *host identification has changed* after a reinstall is cleared with `ssh-keygen -R <pi-ip>`.
- **`ssh` times out or the laptop cannot reach the Pi.** Laptop and Pi must be on the same hotspot (not the campus Wi-Fi). Check on the phone that both are listed as connected. `Connection refused` means SSH is off on the Pi (A0.4).
- **`sudo` asks for a password you don't know.** On the laptop it is the Ubuntu password (reset it as in 4.1). On the Pi it is the password set in Raspberry Pi Imager.
- **The Pi restarts, freezes, or `vcgencmd get_throttled` is not `0x0`.** Not enough power: use the official 5 V 3 A supply, not a laptop USB port.
- **`No cameras available`.** The ribbon cable is loose or the wrong way round; switch off and redo 0.2.
- **`ModuleNotFoundError` (e.g. `paho` or `cv2`) on the Pi.** The Python environment is not active: `cd ~/iot-project/edge && source ../.venv/bin/activate` (A1).
- **The backend log says it cannot connect to MQTT.** Check `MQTT_URL` has the current `<pi-ip>`, the broker accepts the laptop (A2), and the Pi is on.
- **The camera is busy.** Only one program can use it. Stop the agent (or `sudo systemctl stop meter-agent`) before `capture.py`, `calibrate.py` or `ocr_test.py`.
- **Every reading is rejected as *register rollback* or *implausible jump*.** The register on the meter went backwards or jumped compared with the last stored value. With the mock meter this happens if the page is reset, or kept running while the backend is off; with the simulator, after a restart. Pause the mock meter (tap the screen, then **Pause**) when you stop the backend, or clear the old readings (energy totals restart from 0; temperature/humidity data is kept):

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

- **Readings jump about or appear twice.** The simulator and the Pi are both publishing to `MTR-01`. Run `bash run.sh stop` and start only the backend.
- **The power figure is 60× too high or too low.** `TIME_SCALE` on the backend does not match the mock meter's speed.
- **Many skipped rounds.** Check `latest_snapshot.jpg` and the debug pictures from `ocr_test.py`: glare, a dim tablet, or a moved camera. Re-run `calibrate.py`; for an LED display try `--exposure 20000`.
- **No temperature/humidity.** Run `cd ~/iot-project && .venv/bin/python edge/env_test.py` on the Pi; it says what to check (the line in `config.txt`, a restart, the wiring). See A3.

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
