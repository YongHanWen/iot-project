#!/usr/bin/env bash
# Start backend + simulator in the background (logs in ./logs). Stop with: bash run.sh stop
cd "$(dirname "$0")"; mkdir -p logs
TIME_SCALE=${TIME_SCALE:-60}
if [ "$1" = "stop" ]; then
  pkill -f "^node server.js"; pkill -f "simulate_pi.py"; echo stopped; exit 0
fi
[ -d simulator/.venv ] || { python3 -m venv simulator/.venv && simulator/.venv/bin/pip install -q -r simulator/requirements.txt; }
[ -d backend/node_modules ] || (cd backend && npm install --no-audit --no-fund)
(cd backend && SIM_TIME_SCALE=$TIME_SCALE nohup node server.js > ../logs/backend.log 2>&1 &)
sleep 2
nohup simulator/.venv/bin/python -u simulator/simulate_pi.py --time-scale "$TIME_SCALE" > logs/simulator.log 2>&1 &
echo "backend + simulator started → http://localhost:3000  (logs in ./logs)"
