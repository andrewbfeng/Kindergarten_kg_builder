#!/bin/bash
# Start (or update) Postgres + pgvector, listening on 127.0.0.1 only.
# Run from the repository folder on the server:  sudo ./deploy/up.sh
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "Missing .env: cp .env.example .env and set POSTGRES_PASSWORD" >&2; exit 1
fi
pw=$(sed -n 's/^POSTGRES_PASSWORD=//p' .env)
if [ "$pw" = "change-me" ] || [ "$pw" = "kg" ] || [ "${#pw}" -lt 12 ]; then
  echo "Set a strong POSTGRES_PASSWORD (12+ characters) in .env, e.g. openssl rand -base64 24" >&2; exit 1
fi

docker compose up -d db
echo "Waiting for Postgres..."
for _ in $(seq 1 30); do
  if docker compose exec -T db pg_isready -U kg -d kg >/dev/null 2>&1; then
    echo "Postgres is ready on 127.0.0.1:5432"; exit 0
  fi
  sleep 2
done
echo "Postgres did not become ready; see: docker compose logs db" >&2
exit 1
