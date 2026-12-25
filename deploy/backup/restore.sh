#!/usr/bin/env bash
# Replaces ALL current data with a backup. Read docs/runbook.md first.
#   bash deploy/backup/restore.sh backups/20261225T120000Z --replace-everything
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows would rewrite paths inside the containers
cd "$(dirname "$0")/../.."
from="${1:?Give the backup folder}"
[ "${2:-}" = "--replace-everything" ] || { echo "Add --replace-everything to confirm."; exit 1; }
db="${DB_NAME:-support}"
(cd "$from" && sha256sum -c --quiet SHA256SUMS)
docker compose --profile app stop web worker api
docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres -qc "DROP DATABASE IF EXISTS $db WITH (FORCE)" -c "CREATE DATABASE $db"
docker compose exec -T postgres pg_restore -U postgres -d "$db" --exit-on-error < "$from/database.dump"
docker compose stop storage
docker compose run --rm -T --no-deps --entrypoint sh storage -c 'rm -rf /data/* && tar -C /data -xzf -' < "$from/files.tar.gz"
docker compose --profile app up -d --wait
