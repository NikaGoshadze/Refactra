#!/usr/bin/env bash
# Nightly PostgreSQL backup, run by refactra-backup.timer. Keeps 14 days on this server.
#
# Settings come from /etc/refactra/backup.env (deploy/backup.env.example):
# - REFACTRA_BACKUP_AGE_RECIPIENT: an age public key. Each dump is encrypted to it as it is
#   written, so no unencrypted copy touches the disk; the private key stays off the server.
# - REFACTRA_BACKUP_REMOTE: an rclone remote and path. Each encrypted dump is copied there, and
#   remote copies older than REFACTRA_BACKUP_REMOTE_KEEP_DAYS (default 30) are removed.
#   Unencrypted dumps never leave the server, so a remote without a recipient is refused.
# The health check's marker is updated only after every configured step succeeds.
# Restore: see deploy/README.md.
set -euo pipefail

backup_dir=${REFACTRA_BACKUP_DIR:-/var/backups/refactra}
marker=${REFACTRA_BACKUP_MARKER:-/var/backups/refactra.last-success}
keep_days=14
recipient=${REFACTRA_BACKUP_AGE_RECIPIENT:-}
remote=${REFACTRA_BACKUP_REMOTE:-}
remote_keep_days=${REFACTRA_BACKUP_REMOTE_KEEP_DAYS:-30}
compose=(docker compose -f /opt/refactra/deploy/compose.production.yaml --env-file /etc/refactra/refactra.env)

if [[ -n "$remote" && -z "$recipient" ]]; then
  echo "REFACTRA_BACKUP_REMOTE needs REFACTRA_BACKUP_AGE_RECIPIENT: unencrypted dumps never leave this server." >&2
  exit 2
fi
if [[ ! "$remote_keep_days" =~ ^[1-9][0-9]*$ ]]; then
  echo "REFACTRA_BACKUP_REMOTE_KEEP_DAYS must be a whole number of days." >&2
  exit 2
fi

umask 077
mkdir -p "$backup_dir"
chmod 700 "$backup_dir"
target="$backup_dir/refactra-$(date -u +%Y%m%dT%H%M%SZ).dump"
[[ -n "$recipient" ]] && target="$target.age"
trap 'rm -f "$target.partial"' EXIT

# Custom format compresses and lets pg_restore pick tables; write to a temporary name first.
# The variables expand inside the database container, so the single quotes are intended.
# shellcheck disable=SC2016
dump=("${compose[@]}" exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom')
if [[ -n "$recipient" ]]; then
  "${dump[@]}" | age --recipient "$recipient" > "$target.partial"
else
  "${dump[@]}" > "$target.partial"
  echo "Warning: REFACTRA_BACKUP_AGE_RECIPIENT is not set, so this dump is unencrypted and stays on this server only." >&2
fi
mv "$target.partial" "$target"
chmod 600 "$target"

if [[ -n "$remote" ]]; then
  rclone copy --no-traverse "$target" "$remote"
  rclone delete --min-age "${remote_keep_days}d" --include 'refactra-*.dump.age' "$remote"
fi

# A timestamp only, readable by the health check, which cannot read the dumps themselves.
touch "$marker"
chmod 644 "$marker"

find "$backup_dir" \( -name 'refactra-*.dump' -o -name 'refactra-*.dump.age' \) -type f -mtime +"$keep_days" -delete
echo "Backup written: $target${remote:+ (copied to $remote)}"
