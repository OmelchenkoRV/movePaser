#!/usr/bin/env bash
# Back up the production database: run by every deploy before it changes
# anything (.github/workflows/deploy-production.yml, "Create backup"), and
# by hand from /opt/movepaser:
#
#   ./backup_database.sh
#
# PostgreSQL runs on the VPS itself, so the dump runs as its postgres user
# over the local socket and needs no password. The database name comes from
# .env.prod. Each run writes one compressed dump in PostgreSQL's custom
# format to backups/, which the deploy's rsync leaves alone, checks that
# pg_restore can read it, and keeps the newest $BACKUP_KEEP (default 10).
# Any failure exits non-zero, which stops the deploy.
#
# Restore one with restore_database.sh.
set -euo pipefail

cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: the dump runs as the postgres user." >&2
    exit 1
fi

KEEP="${BACKUP_KEEP:-10}"
DB_NAME="$(sed -n 's/^DB_NAME=//p' .env.prod | tail -1 | tr -d "\"'\r")"
if [ -z "$DB_NAME" ]; then
    echo "No DB_NAME in .env.prod." >&2
    exit 1
fi

mkdir -p backups
chmod 700 backups
file="backups/${DB_NAME}_$(date -u +%Y%m%d_%H%M%SZ).dump"
part="${file}.part"
trap 'rm -f "$part"' EXIT

runuser -u postgres -- pg_dump --format=custom --dbname="$DB_NAME" > "$part"
pg_restore --list "$part" > /dev/null     # a dump pg_restore cannot read is no backup
chmod 600 "$part"
mv "$part" "$file"
echo "Backup: $file ($(du -h "$file" | cut -f1))"

# The newest $KEEP stay.
ls -1t backups/"${DB_NAME}"_*.dump | tail -n +"$((KEEP + 1))" | while read -r old; do
    rm -f -- "$old"
    echo "Removed the older backup $old"
done
