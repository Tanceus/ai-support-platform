#!/usr/bin/env bash
# Proves that a backup can be restored. It uses a separate database and changes no live data:
#   bash deploy/backup/verify.sh backups/20261225T120000Z
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows would rewrite paths inside the containers
cd "$(dirname "$0")/../.."
from="${1:?Give the backup folder}"
source_db="${DB_NAME:-support}"; copy="restore_check"
psql() { docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U postgres "$@"; }
(cd "$from" && sha256sum -c --quiet SHA256SUMS)
start=$SECONDS
psql -qc "DROP DATABASE IF EXISTS $copy WITH (FORCE)" -c "CREATE DATABASE $copy"
trap 'psql -qc "DROP DATABASE IF EXISTS $copy WITH (FORCE)"' EXIT
docker compose exec -T postgres pg_restore -U postgres -d "$copy" --exit-on-error < "$from/database.dump"
echo "restored in $((SECONDS - start)) s"
count="SELECT (SELECT count(*) FROM tenants), (SELECT count(*) FROM users), (SELECT count(*) FROM conversations), (SELECT count(*) FROM messages), (SELECT count(*) FROM chunks), (SELECT count(*) FROM audit_log)"
echo "live now:  $(psql -Atd "$source_db" -c "$count")"
echo "restored:  $(psql -Atd "$copy" -c "$count")"
missing="$(psql -Atd "$copy" -c "SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relname IN ('conversations','messages','chunks','approvals') AND NOT relforcerowsecurity")"
[ "$missing" = 0 ] && echo "tenant isolation is active in the copy" || { echo "row security is missing"; exit 1; }
tar -tzf "$from/files.tar.gz" > /dev/null && echo "file archive is readable"
