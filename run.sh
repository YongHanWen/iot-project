#!/usr/bin/env bash
# Start the backend on the laptop (logs in ./logs).
#   bash run.sh            backend + simulator (no Pi needed); TIME_SCALE=60 by default
#   bash run.sh backend    backend only, for the real Raspberry Pi; TIME_SCALE=1 by default
#                          set TIME_SCALE to the mock digital meter's speed (e.g. TIME_SCALE=60 for x60)
#                          set MQTT_URL if the broker runs on the Pi, e.g. MQTT_URL=mqtt://192.168.43.20:1883
#   bash run.sh stop       stop everything
cd "$(dirname "$0")"; mkdir -p logs
MODE=${1:-sim}
if [ "$MODE" = "stop" ]; then
  pkill -f "^node server.js"; pkill -f "simulate_pi.py"; echo stopped; exit 0
fi
if [ "$MODE" = "backend" ]; then TIME_SCALE=${TIME_SCALE:-1}; else TIME_SCALE=${TIME_SCALE:-60}; fi
[ -d backend/node_modules ] || (cd backend && npm install --no-audit --no-fund)
(cd backend && SIM_TIME_SCALE=$TIME_SCALE nohup node server.js > ../logs/backend.log 2>&1 &)
sleep 2
if [ "$MODE" = "backend" ]; then
  echo "backend started (time scale x$TIME_SCALE, broker ${MQTT_URL:-mqtt://localhost:1883}) → http://localhost:3000"
  echo "Make sure the simulator is NOT running: two publishers on MTR-01 give duplicate and jumping readings."
  exit 0
fi
[ -d simulator/.venv ] || { python3 -m venv simulator/.venv && simulator/.venv/bin/pip install -q -r simulator/requirements.txt; }
nohup simulator/.venv/bin/python -u simulator/simulate_pi.py --time-scale "$TIME_SCALE" \
  --env-scenario "${ENV_SCENARIO:-normal}" > logs/simulator.log 2>&1 &
echo "backend + simulator started (x$TIME_SCALE) → http://localhost:3000  (logs in ./logs)"
