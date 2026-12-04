#!/usr/bin/env bash
# One-time system setup (needs root). Run:  sudo bash setup.sh
set -euo pipefail
cd "$(dirname "$0")"

apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  nodejs npm postgresql mosquitto mosquitto-clients python3-venv

systemctl enable --now mosquitto
systemctl enable --now postgresql

# App role + database (idempotent)
sudo -u postgres psql -v ON_ERROR_STOP=1 <<'SQL'
DO $$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'meter') THEN
    CREATE ROLE meter LOGIN PASSWORD 'meter_pass';
  END IF;
END $$;
SQL
sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='meters_db'" | grep -q 1 \
  || sudo -u postgres createdb -O meter meters_db

PGPASSWORD=meter_pass psql -h localhost -U meter -d meters_db -v ON_ERROR_STOP=1 -f db/schema.sql

echo
echo "Setup complete: mosquitto=$(systemctl is-active mosquitto) postgresql=$(systemctl is-active postgresql)"
