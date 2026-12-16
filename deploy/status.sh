#!/bin/bash
# Show database container, readiness, node count and latest backups.
# Run from the repository folder on the server:  sudo ./deploy/status.sh
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

docker compose ps db
docker compose exec -T db pg_isready -U kg -d kg
docker compose exec -T db psql -U kg -d kg -tAc "SELECT count(*) || ' nodes, ' || (SELECT count(*) FROM kg_edge) || ' edges' FROM kg_node" 2>/dev/null \
  || echo "Tables not created yet: run scripts/kg.py init (see docs/deploy-tencent.md)"
echo "Latest backups:"
find "${BACKUP_DIR:-/var/backups/kg}" -name 'kg-*.sql.gz' -printf '%TY-%Tm-%Td %TH:%TM  %8s  %f\n' 2>/dev/null | sort -r | head -3
