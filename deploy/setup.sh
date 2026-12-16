#!/bin/bash
# One-time server setup on Ubuntu (Tencent Cloud Lighthouse). Safe to run again.
# Installs Docker, uses Tencent's Docker Hub mirror, and schedules a daily backup.
# Run from the repository folder on the server:  sudo ./deploy/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
repo=$(pwd)

if [ "$(id -u)" -ne 0 ]; then echo "Run with sudo: sudo ./deploy/setup.sh" >&2; exit 1; fi
if ! command -v apt-get >/dev/null; then echo "Only Ubuntu/Debian is supported" >&2; exit 1; fi

echo "== Listening ports before setup (this script does not change other services):"
ss -tlnp || true

if ! command -v docker >/dev/null; then
  echo "== Installing Docker"
  apt-get update
  apt-get install -y docker.io docker-compose-v2
fi
systemctl enable --now docker

if [ ! -f /etc/docker/daemon.json ]; then
  echo "== Using Tencent Cloud's Docker Hub mirror"
  echo '{"registry-mirrors": ["https://mirror.ccs.tencentyun.com"]}' > /etc/docker/daemon.json
  systemctl restart docker
else
  echo "== /etc/docker/daemon.json exists; leaving it unchanged"
fi

if grep -q ':5432 ' <<<"$(ss -tln)" && [ -z "$(docker compose ps -q db 2>/dev/null)" ]; then
  echo "Port 5432 is already used by another program. Stop it or change the port first." >&2
  exit 1
fi

echo "== Daily backup at 03:30 to /var/backups/kg (kept 14 days)"
install -d -m 700 /var/backups/kg
echo "30 3 * * * root $repo/deploy/backup.sh >> /var/log/kg-backup.log 2>&1" > /etc/cron.d/kg-backup

echo "== Done. Next: cp .env.example .env, set POSTGRES_PASSWORD, then: sudo ./deploy/up.sh"
