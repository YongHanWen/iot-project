# Edge Vision-Based Digital Meter Reading and Remote Inspection System

A camera on a Raspberry Pi reads a 7-segment kWh meter, so nobody has to walk to the meter and write the number down. The reading, and the air temperature and humidity next to the meter, go over MQTT to a laptop. The laptop checks each reading, stores it in PostgreSQL, tracks energy use against a budget, raises alarms, and shows it all on a live web dashboard.

Term project for NTU COMME5047 Introduction to the Internet of Things. Industry partner: NEXCOM International Co., Ltd.

This README is the user manual: how to set the system up, run it every day, use the dashboard and the mock digital meter, and fix common problems.

**Contents**

1. [About this prototype](#1-about-this-prototype)
2. [How it works](#2-how-it-works)
3. [Repository layout](#3-repository-layout)
4. [Set up the laptop (once)](#4-set-up-the-laptop-once), then [what to do after setup](#what-to-do-after-setup)
5. [Set up the Raspberry Pi (once)](#5-set-up-the-raspberry-pi-once)
6. [Everyday use](#6-everyday-use)
7. [Try it without hardware: the simulator](#7-try-it-without-hardware-the-simulator)
8. [Reference: MQTT, checks, database, settings, REST API](#8-reference)
9. [Troubleshooting](#9-troubleshooting)
10. [Known limits and future work](#10-known-limits-and-future-work)
11. [Team](#11-team)

---

## 1. About this prototype

The complete system (camera OCR, DHT22, MQTT, backend, database and dashboard) runs end to end on three devices: a Raspberry Pi 4 with a camera and sensor, a laptop, and a tablet showing a mock digital meter in place of a real one. In a one-hour run on 5 Dec 2026 every camera reading was published and none was wrong. Results and analysis are in the term report.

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
│  └─ tests/test_a.sql    queries used to summarise the one-hour run in the report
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

1. Get the code: install [Git for Windows](https://git-scm.com/download/win), then `git clone https://github.com/YongHanWen/iot-project.git` and `cd iot-project`. Install [Node.js](https://nodejs.org/) (LTS), [PostgreSQL](https://www.postgresql.org/download/windows/) (remember the `postgres` password; tick *Command Line Tools*), and [Mosquitto](https://mosquitto.org/download/) (for `mosquitto_sub`/`mosquitto_pub`; for the simulator it is also the local broker). Make sure PostgreSQL's `bin` folder is on your `PATH`.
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

1. **Optional, 2 minutes: check the laptop side works.** In `~/iot-project`, run `bash run.sh`, open http://localhost:3000 in your Windows browser, and watch a reading arrive every 5 s. Then stop it with `bash run.sh stop`. This uses the simulator (Section 7); you do not need it for the real system.
2. **Put the hardware together and set up the Raspberry Pi, once:** Section 5, Part 0 (camera, sensor, power, hotspot) and Part A (login, software, broker, sensor driver, tablet page, calibration).
3. **Use the system:** Section 6. Do Part B every session.

Never run the simulator and the Pi at the same time: two programs sending readings for the same meter give duplicate, jumping readings.

## 5. Set up the Raspberry Pi (once)

This section goes in order: **Part 0** puts the hardware together and **Part A** sets up the Pi. Both are done once; what you do every session is Part B in Section 6. Skip any step that is already done.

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
3. Below the meter are its controls. It starts in **LCD** style (the button offers *Switch to LED*). Choose the **Speed** (e.g. ×60) and set the **Load** slider (e.g. 1,200 W). Then tap **Camera mode**: the page goes full screen, hides the controls, enlarges the meter and, where the browser allows, keeps the screen on. In camera mode, **tap the screen** to show *Pause*, *Full screen* and *Exit camera mode* for a few seconds. The page remembers its value, speed and load if reloaded.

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

## 6. Everyday use

### Part B: start, check and stop (every session)

**B0. Power and network**

1. Turn on the phone hotspot. Connect the laptop and the tablet to it.
2. Plug in the Pi's power supply and wait about a minute.
3. Find `<pi-ip>` (A0.3; it may have changed) and log in from the laptop: `ssh <user>@<pi-ip>`. This tab is the Pi terminal.
4. Open a second laptop tab for the laptop terminal and `cd ~/iot-project`.
5. The laptop and the Pi each have their own copy of the code. Before a demo, check that both are on the latest version: run `git pull` and then `git log -1 --oneline` in `~/iot-project` in both terminals; both must show the same commit. Use the up-to-date copy on the laptop: if you keep more than one clone there, `cd` into the one that `git pull` updated.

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
MAX_DELTA_KWH=10 TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend
```

Replace `<pi-ip>` with the real address, e.g. `MQTT_URL=mqtt://172.20.10.4:1883`. `TIME_SCALE` must equal the speed set on the tablet (×60 here), otherwise the power figure is off by that factor; use `TIME_SCALE=1` for a real meter.

It must print `backend started (time scale x60, broker ...)`. If it prints `backend + simulator started`, this copy of `run.sh` is out of date and ignores `backend`: run `bash run.sh stop`, `git pull`, and start again.

`MAX_DELTA_KWH=10` is for the demo with the mock meter at ×60. A reading is rejected when it is more than `MAX_DELTA_KWH` above the last valid one (8, What the backend checks). At ×60 the meter adds about 0.1 kWh every 5 s at 1,200 W, and about 0.25 kWh during a power spike, so with the default of 1.0 kWh a camera pause of about 45 s already rejects every later reading. A limit of 10 rides out a pause of a few minutes, while a misread tens digit (+10 kWh or more) is still rejected. For a real meter at `TIME_SCALE=1`, leave the default.

To check which limit the running backend uses (laptop terminal):

```bash
tr '\0' '\n' < /proc/$(pgrep -f "node server.js")/environ | grep MAX_DELTA
```

It prints `MAX_DELTA_KWH=10`, or nothing if the default (1.0) is in use. If `pgrep -af "node server.js"` lists more than one backend, run `bash run.sh stop` and start again: a second backend cannot take port 3000, and the old one keeps running with its old settings.

**B4. Check.** Open http://localhost:3000 in Chrome on the laptop. The `edge: online` pill is green, a new reading arrives every 5 s, and the big register shows the same number as the tablet. If not:

- readings arrive but the readings table says *register rollback* or *implausible jump*: the database still holds readings from an earlier session with a different meter value. Clear them in the laptop terminal, and the next reading starts a fresh total:

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

- laptop terminal: `tail -20 logs/backend.log` (it must say it connected to MQTT);
- Pi terminal: is the agent printing `[edge] #...` lines?
- Section 9 lists common problems.

**To stop:** Ctrl+C in the Pi terminal (stops the agent); `bash run.sh stop` in the laptop terminal (stops the backend). Pause the mock meter while the backend is off (in camera mode tap the screen, then **Pause**), so the next reading is not rejected as a jump. Shut the Pi down with `sudo shutdown now` and wait for the green light to stop blinking before unplugging it.

### Using the dashboard

Open http://localhost:3000 on the laptop. Everything updates live; there is nothing to refresh.

| Part of the page | What it shows | What you can do |
|---|---|---|
| Pills at the top right | `edge: online/offline` (the Pi, from its MQTT status) and `dashboard: live` (the page's connection to the backend) | Nothing; if `edge` is offline, see Section 9 |
| Banners under the title | Yellow *Approaching budget* at the warning level, red *Budget exceeded* at 100%; an environment banner when a temperature or humidity flag is active | Act on them; they clear by themselves |
| Register card | The last valid reading in 7-segment digits, the energy since the previous reading (Δ), the estimated power and the OCR confidence | Compare with the meter |
| Budget card | Energy used today against the limit, with a progress bar and the state | Change **Limit kWh** and **Warn at %**, then **Save** |
| Time span buttons | **15 min**, **1 h** or **24 h** | All charts change together and share one time axis |
| Power charts | Cumulative register (kWh), energy per reading (Δ kWh), estimated load (W) | Hover for exact values |
| Environment card | Temperature, humidity and dew point at the meter, and the active flags; **No data** if the sensor has been silent for 60 s | Open **Thresholds** to change the limits, then **Save**; flags are re-checked at once |
| Temperature/dew point and humidity charts | The air next to the meter | Hover for exact values |
| Environment events | Each flag with its level and its start and end time | Read only |
| Recent readings | The last 25 readings: OCR text, Δ kWh, power, confidence, the air at that moment, and *valid* or the reason it was rejected; rejected sensor messages are listed too | Read only |

**Budget period.** The dashboard uses a daily budget that restarts at midnight (Taipei time). A monthly budget can be set through the REST API: `PUT /api/budget/MTR-01` with `"period": "monthly"` (Section 8).

**Environment limits.** The defaults (35/40 °C, 70/80 %RH, 3 °C dew-point margin) suit a plant's electrical room. In a humid room without air-conditioning the humidity flags may stay on; set the limits for your site in **Thresholds**.

**Alarms for other programs.** Budget and environment alarms are also published on MQTT (`…/alarm` and `…/env_alarm`, retained), so another program can subscribe to them (Section 8).

### Using the mock digital meter

The page `mock_meter.html` stands in for a real meter. Open it on the tablet as in step A5.

| Control | What it does |
|---|---|
| **Meter value (kWh)** + **Set** | Sets the register. A lower value needs a second tap on **Set**; clear old readings first (below), or every new reading is rejected as *register rollback* |
| **Load** slider | The power being "used", 0–3,000 W |
| **Speed** | ×1 (real time), ×10, ×60 (1 s = 1 min) or ×600. Start the backend with the same `TIME_SCALE`, or its power figure is off by that factor |
| **Pause** | Stops the count, e.g. while the backend is off |
| **Power spike** | Adds 1,800 W for 30 s |
| **Glitch digit** | Shows a half-changed digit for a moment, to see the OCR's vote at work |
| **Switch to LED / LCD**, **Hide ghost segments** | Display style |
| **Camera mode** | Full screen, controls hidden, meter enlarged, screen kept on where the browser allows. Tap the screen for *Pause*, *Full screen* and *Exit camera mode* |
| **Full screen**, **Hide controls** | Each on its own |

The page remembers its value, speed and load when reloaded. With a keyboard: **C** camera mode, **F** full screen, **H** hide controls, **Space** pause, **S** spike, **G** glitch.

### Clearing old data

Each new meter reading is checked against the last one stored, and the budget adds up today's readings. Clear the meter readings when you start a fresh session with a different meter value (laptop terminal):

```bash
PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
```

Temperature and humidity data do not need clearing. For a completely clean start, clear everything and restart the backend:

```bash
bash run.sh stop
PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE env_events, env_readings, readings;"
MAX_DELTA_KWH=10 TIME_SCALE=60 MQTT_URL=mqtt://<pi-ip>:1883 bash run.sh backend
```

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
sudo systemctl stop meter-agent          # stop it, e.g. before calibrate.py
```

## 7. Try it without hardware: the simulator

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

> **Restarting the simulator on an old database:** the simulator starts its register again from 1234.6, so every reading is rejected as *register rollback*. Clear the old readings first (Section 6, *Clearing old data*).

Logs are in `logs/`. Stop everything with `bash run.sh stop`.

## 8. Reference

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
| `MAX_DELTA_KWH` | 1.0 | Reject a reading more than this above the last valid one; use 10 for the mock meter at ×60 (B3) |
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

## 9. Troubleshooting

- **The Pi's address changed.** It can change each time the Pi rejoins the hotspot. Find it again (A0.3) and use the new one in `ssh` and `MQTT_URL`. On `ssh`, a warning that the *host identification has changed* after a reinstall is cleared with `ssh-keygen -R <pi-ip>`.
- **`ssh` times out or the laptop cannot reach the Pi.** Laptop and Pi must be on the same hotspot (not the campus Wi-Fi). Check on the phone that both are listed as connected. `Connection refused` means SSH is off on the Pi (A0.4).
- **`sudo` asks for a password you don't know.** On the laptop it is the Ubuntu password (reset it as in 4.1). On the Pi it is the password set in Raspberry Pi Imager.
- **The Pi restarts, freezes, or `vcgencmd get_throttled` is not `0x0`.** Not enough power: use the official 5 V 3 A supply, not a laptop USB port.
- **`No cameras available`.** The ribbon cable is loose or the wrong way round; switch off and redo 0.2.
- **`ModuleNotFoundError` (e.g. `paho` or `cv2`) on the Pi.** The Python environment is not active: `cd ~/iot-project/edge && source ../.venv/bin/activate` (A1).
- **The backend log says it cannot connect to MQTT.** Check `MQTT_URL` has the current `<pi-ip>`, the broker accepts the laptop (A2), and the Pi is on.
- **The camera is busy.** Only one program can use it. Stop the agent (or `sudo systemctl stop meter-agent`) before `capture.py`, `calibrate.py` or `ocr_test.py`.
- **Every reading is rejected as *register rollback* or *implausible jump*.** The register on the meter went backwards or jumped compared with the last stored value. With the mock meter this happens if the page is reset, or kept running while the backend or the agent is off, or the camera lagged for a while; with the simulator, after a restart. Each reading is compared with the last *valid* one, and rejected readings never replace it, so once the gap is larger than `MAX_DELTA_KWH` every later reading is rejected too and it does not recover by itself. This keeps one misread from spoiling all later readings. Pause the mock meter (tap the screen, then **Pause**) when you stop the backend or the agent, start the backend with `MAX_DELTA_KWH=10` (B3), or clear the old readings (energy totals restart from 0; temperature/humidity data is kept; no restart is needed, and power shows `–` for the first few readings):

  ```bash
  PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -c "TRUNCATE readings;"
  ```

- **Readings jump about or appear twice.** The simulator and the Pi are both publishing to `MTR-01`. Run `bash run.sh stop` and start only the backend.
- **`bash run.sh backend` prints `backend + simulator started`.** That copy of the code is out of date: its `run.sh` has no backend-only mode and always starts the simulator. Run `bash run.sh stop`, `git pull`, check `git log -1 --oneline` matches GitHub, and start again (B3).
- **`MAX_DELTA_KWH` seems to have no effect.** The backend was started without it, or an old backend is still running. Check with the `/proc/.../environ` command in B3, then `bash run.sh stop` and start again with the setting in front.
- **The power figure is 60× too high or too low.** `TIME_SCALE` on the backend does not match the mock meter's speed.
- **Many skipped rounds.** Check `latest_snapshot.jpg` and the debug pictures from `ocr_test.py`: glare, a dim tablet, or a moved camera. Re-run `calibrate.py`; for an LED display try `--exposure 20000`.
- **No temperature/humidity.** Run `cd ~/iot-project && .venv/bin/python edge/env_test.py` on the Pi; it says what to check (the line in `config.txt`, a restart, the wiring). See A3.

## 10. Known limits and future work

**Known limits**

- A misread that passes all four backend rules (high confidence, small upward step) becomes the new baseline, and correct readings after it are rejected as rollback until the real value catches up.
- The real camera has been run for one hour, on the mock digital meter on a tablet. A real LCD behind glass adds glare, and a multiplexed LED display can flicker.
- The tracker keeps the digit boxes while they still read, even when fewer of the 5 photos agree; it re-fits them only after a larger drift.
- The database password is in `setup.sh` and the default `DATABASE_URL`. Change it before sharing a deployment.

**Future work**

- 24-hour unattended run (CPU temperature, memory, skipped rounds over time) and fault drills: Wi-Fi off, Pi reboot with start on boot, sensor unplugged.
- Time the display-to-dashboard delay frame by frame, and time each alarm.
- Re-fit the digit boxes as soon as fewer than 5 of 5 photos agree for a minute.
- Test whether temperature and humidity explain OCR rejections: runs with the air-conditioning on and off, `/api/analysis/env-rejections`, and tuning the 3 °C condensation margin with site data.
- Fit hourly energy against temperature on a real load that includes cooling.
- Real meters: LCD behind glass and multiplexed LED, with a light hood and a fixed exposure.
- Publish the photo crop of every reading and show it on the dashboard.
- Hold a reading that disagrees with the trend until later readings confirm it; handle register rollover at 99999.9.
- Electricity cost and an end-of-period forecast on the budget card.
- More meters (meter selector on the dashboard) and an industrial gateway in place of the Pi.

## 11. Team

Zi Xian Liew and Han Wen Yong

Instructors: Prof. Alexander (Alex) I-Chi Lai (National Taiwan University) and Prof. Shu-Han Liao (Tamkang University)

Industry mentor: Maverick Liu, Product Development Manager, NEXCOM International Co., Ltd.
