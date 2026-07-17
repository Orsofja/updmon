#!/usr/bin/env sh
set -eu

BACKUP_DIR="${BACKUP_DIR:-/backups}"
STAMP="$(date +%Y%m%d_%H%M%S)"
mkdir -p "$BACKUP_DIR"

pg_dump \
  --host="${POSTGRES_HOST:-db}" \
  --port="${POSTGRES_PORT:-5432}" \
  --username="${POSTGRES_USER:-updates_control}" \
  --dbname="${POSTGRES_DB:-updates_control}" \
  --format=custom \
  --file="$BACKUP_DIR/updates_control_$STAMP.dump"

find "$BACKUP_DIR" -name "updates_control_*.dump" -type f -mtime +30 -delete
