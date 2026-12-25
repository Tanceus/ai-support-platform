#!/usr/bin/env bash
# Saves the database and the uploaded files: bash deploy/backup/backup.sh [folder]
# With a managed database and bucket, use the provider's snapshots and versioning instead.
set -euo pipefail
export MSYS_NO_PATHCONV=1 # Git Bash on Windows would rewrite paths inside the containers
cd "$(dirname "$0")/../.."
out="${1:-backups}/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$out"
start=$SECONDS
docker compose exec -T postgres pg_dump -U postgres -Fc "${DB_NAME:-support}" > "$out/database.dump"
docker compose exec -T storage tar -C /data -czf - . > "$out/files.tar.gz"
(cd "$out" && sha256sum database.dump files.tar.gz > SHA256SUMS)
echo "$out saved in $((SECONDS - start)) s"
