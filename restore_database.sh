#!/usr/bin/env bash
# Restore the production database from a dump made by
# backup_database.sh. From /opt/movepaser:
#
#   ./restore_database.sh                    # list the backups
#   ./restore_database.sh backups/<file>     # restore that one
#
# It stops the worker and the API, backs up the database as it is now (so
# the restore can be undone), replaces the database with the dump, runs the
# migrations so the schema matches the code on the VPS (a dump from before
# a deploy holds the schema of before it), and starts them again. Before
# replacing anything it asks for the database name to be typed;
# RESTORE_CONFIRM=<database name> answers that for a script.
set -euo pipefail

cd "$(dirname "$0")"

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: the restore runs as the postgres user." >&2
    exit 1
fi

DB_NAME="$(sed -n 's/^DB_NAME=//p' .env.prod | tail -1 | tr -d "\"'\r")"
if [ -z "$DB_NAME" ]; then
    echo "No DB_NAME in .env.prod." >&2
    exit 1
fi
COMPOSE="${COMPOSE:-docker compose --env-file .env.prod -f docker-compose.yml -f docker-compose.prod.yml}"

if [ $# -ne 1 ]; then
    echo "Backups of $DB_NAME, newest first:"
    ls -1t backups/"${DB_NAME}"_*.dump 2>/dev/null | while read -r f; do
        echo "  $f  ($(du -h "$f" | cut -f1))"
    done
    echo
    echo "Restore one with: $0 backups/<file>"
    exit 1
fi

file="$1"
if [ ! -f "$file" ]; then
    echo "No such file: $file" >&2
    exit 1
fi
pg_restore --list "$file" > /dev/null

echo "This replaces the database $DB_NAME with $file ($(du -h "$file" | cut -f1))."
answer="${RESTORE_CONFIRM:-}"
if [ -z "$answer" ]; then
    read -r -p "Type the database name to go on: " answer
fi
if [ "$answer" != "$DB_NAME" ]; then
    echo "Not restored."
    exit 1
fi

echo "Stopping the worker and the API..."
$COMPOSE stop api postgres_worker

on_failure() {
    echo
    echo "The restore failed. The worker and the API are left stopped." >&2
    echo "The database as it was before is in $before; restore it with:" >&2
    echo "  RESTORE_CONFIRM=$DB_NAME $0 $before" >&2
}
before="(none yet)"
trap on_failure ERR

echo "Backing up the database as it is now..."
BACKUP_KEEP=100000 bash backup_database.sh       # prune nothing, the dump to restore included
before="$(ls -1t backups/"${DB_NAME}"_*.dump | head -1)"

echo "Replacing $DB_NAME..."
runuser -u postgres -- dropdb --force --if-exists "$DB_NAME"
runuser -u postgres -- createdb "$DB_NAME"
runuser -u postgres -- pg_restore --exit-on-error --dbname="$DB_NAME" < "$file"

count() {
    runuser -u postgres -- psql -d "$DB_NAME" -tAc "SELECT count(*) FROM $1"
}
echo "Restored: $(count listing_snapshots) snapshots, $(count listings) listings, $(count dwellings) houses;" \
     "schema revision $(runuser -u postgres -- psql -d "$DB_NAME" -tAc 'SELECT version_num FROM alembic_version')."

echo "Bringing the schema up to the code's revision..."
$COMPOSE run --rm --no-deps postgres_worker alembic upgrade head
trap - ERR

echo "Starting the worker and the API..."
$COMPOSE start postgres_worker api

echo
echo "Done. The database before the restore is in $before."
