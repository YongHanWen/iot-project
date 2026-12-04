#!/usr/bin/env bash
# Run meter_agent.py as a systemd service, so it starts on boot and restarts if it crashes.
#   bash install_service.sh                 # broker on this Pi (localhost)
#   bash install_service.sh --host 1.2.3.4  # any meter_agent.py options can be added
# Check:  systemctl status meter-agent     Logs:  journalctl -u meter-agent -f
# Remove: sudo systemctl disable --now meter-agent
set -euo pipefail
cd "$(dirname "$0")"
DIR=$(pwd)
PY=$(for p in "$DIR/.venv/bin/python" "$DIR/../.venv/bin/python"; do [ -x "$p" ] && { echo "$p"; break; }; done)
PY=${PY:-$(command -v python3)}
ARGS=${*:---host localhost}
sudo tee /etc/systemd/system/meter-agent.service > /dev/null <<UNIT
[Unit]
Description=Meter reading edge agent (camera OCR + AM2302 -> MQTT)
After=network-online.target mosquitto.service
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DIR
ExecStart=$PY -u $DIR/meter_agent.py $ARGS
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable --now meter-agent
systemctl --no-pager status meter-agent | head -5
