#!/usr/bin/env bash
set -euo pipefail

# Daily backup script for PostgreSQL and Qdrant production volumes.
# Recommended cron (02:00 AM daily):
#   0 2 * * * /path/to/whatsapp_chatbot/scripts/backup.sh >> /var/log/whatsapp_bot_backup.log 2>&1

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
BACKUP_ROOT="${BACKUP_ROOT:-$ROOT_DIR/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
POSTGRES_USER="${POSTGRES_USER:-whatsapp_user}"
POSTGRES_DB="${POSTGRES_DB:-whatsapp_bot}"
QDRANT_COLLECTION="${QDRANT_COLLECTION_NAME:-business_knowledge}"

STAMP="$(date -u +%Y%m%d_%H%M%S)"
TARGET_DIR="$BACKUP_ROOT/$STAMP"
mkdir -p "$TARGET_DIR"

echo "[$(date -u +%FT%TZ)] Starting backup to $TARGET_DIR"

# 1. PostgreSQL compressed SQL dump
docker compose -f "$COMPOSE_FILE" exec -T postgres \
  pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists \
  | gzip -9 > "$TARGET_DIR/postgres_${POSTGRES_DB}.sql.gz"

echo "[$(date -u +%FT%TZ)] PostgreSQL dump saved"

# 2. Qdrant collection snapshot via internal API inside fastapi_app or qdrant container
SNAP_JSON="$(docker compose -f "$COMPOSE_FILE" exec -T qdrant \
  sh -c "wget -qO- --post-data='' http://127.0.0.1:6333/collections/${QDRANT_COLLECTION}/snapshots || true")"

SNAP_NAME="$(echo "$SNAP_JSON" | sed -n 's/.*"name":"\([^"]*\)".*/\1/p')"
if [[ -n "$SNAP_NAME" ]]; then
  docker compose -f "$COMPOSE_FILE" exec -T qdrant \
    sh -c "wget -qO- http://127.0.0.1:6333/collections/${QDRANT_COLLECTION}/snapshots/${SNAP_NAME}" \
    > "$TARGET_DIR/qdrant_${QDRANT_COLLECTION}_${SNAP_NAME}"
  echo "[$(date -u +%FT%TZ)] Qdrant snapshot saved: $SNAP_NAME"
else
  echo "[$(date -u +%FT%TZ)] Warning: Qdrant snapshot skipped (collection '$QDRANT_COLLECTION' missing or unavailable)"
fi

# 3. Prune backups older than RETENTION_DAYS
find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d -mtime +"$RETENTION_DAYS" -exec rm -rf {} +

echo "[$(date -u +%FT%TZ)] Backup complete (retention=${RETENTION_DAYS}d)"
