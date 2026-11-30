#!/usr/bin/env bash
# Nightly PostgreSQL backup, run by refactra-backup.timer. Keeps the last 14 dumps.
# Restore: see deploy/README.md.
set -euo pipefail

backup_dir=/var/backups/refactra
keep_days=14
compose=(docker compose -f /opt/refactra/deploy/compose.production.yaml --env-file /etc/refactra/refactra.env)

mkdir -p "$backup_dir"
chmod 700 "$backup_dir"
target="$backup_dir/refactra-$(date -u +%Y%m%dT%H%M%SZ).dump"

# Custom format compresses and lets pg_restore pick tables; write to a temporary name first.
# The variables expand inside the database container, so the single quotes are intended.
# shellcheck disable=SC2016
"${compose[@]}" exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > "$target.partial"
mv "$target.partial" "$target"
chmod 600 "$target"
# A timestamp only, readable by the health check, which cannot read the dumps themselves.
touch /var/backups/refactra.last-success
chmod 644 /var/backups/refactra.last-success

find "$backup_dir" -name 'refactra-*.dump' -type f -mtime +"$keep_days" -delete
echo "Backup written: $target"
