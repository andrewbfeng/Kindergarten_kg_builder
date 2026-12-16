#!/bin/bash
# Run the CLI as the server user against the local Compose database.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ ! -r .env ]; then
    echo "Missing .env. See docs/deploy-tencent.md" >&2
    exit 1
fi
# Read the password as data, never as shell code or part of a URL.
PGPASSWORD=$(sed -n 's/^POSTGRES_PASSWORD=//p' .env)
if [ -z "$PGPASSWORD" ] || [ "$PGPASSWORD" = change-me ]; then
    echo "Set POSTGRES_PASSWORD in .env" >&2
    exit 1
fi
export PGPASSWORD
export KG_DSN="host=127.0.0.1 port=5432 user=kg dbname=kg"
export OMP_NUM_THREADS="${OMP_NUM_THREADS:-2}"
exec .venv/bin/python scripts/kg.py "$@"
