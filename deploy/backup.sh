#!/bin/bash
# Dump the kg database to $BACKUP_DIR (default /var/backups/kg) and keep 14 days.
# Runs daily from cron (see setup.sh). Restore: see docs/deploy-tencent.md
set -euo pipefail
cd "$(dirname "$0")/.."

dir=${BACKUP_DIR:-/var/backups/kg}
mkdir -p "$dir"
file="$dir/kg-$(date +%Y%m%d-%H%M%S).sql.gz"
docker compose exec -T db pg_dump -U kg kg | gzip > "$file.tmp"
mv "$file.tmp" "$file"
find "$dir" -name 'kg-*.sql.gz' -mtime +14 -delete
echo "Backup written: $file"
