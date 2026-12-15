#!/bin/sh
# Back up the bot's SQLite database: a consistent copy taken while the bot runs, checked,
# compressed, and deleted after KEEP_DAYS days. Run by checklist-bot-backup.service, which
# sets DATABASE_URL from /etc/checklist-bot/env. See docs/DEPLOYMENT.md.
set -eu
umask 077

KEEP_DAYS=14
BACKUP_DIR=${BACKUP_DIR:-/var/lib/checklist-bot/backups}

case "${DATABASE_URL:-}" in
    sqlite+aiosqlite:///*) database=${DATABASE_URL#sqlite+aiosqlite:///} ;;
    *)
        echo "DATABASE_URL is not an SQLite URL: nothing this script can back up." >&2
        exit 1
        ;;
esac
database=${database%%\?*} # without options such as ?timeout=30
case "$database" in
    /*) ;;
    *)
        echo "DATABASE_URL must give an absolute path on the server: $database" >&2
        exit 1
        ;;
esac
if [ ! -e "$database" ]; then
    if ls "$BACKUP_DIR"/checklist_bot-*.db.gz >/dev/null 2>&1; then
        echo "The database $database is missing, though it was backed up before." >&2
        exit 1
    fi
    echo "No database at $database yet: nothing to back up."
    exit 0
fi

mkdir -p "$BACKUP_DIR"
backup="$BACKUP_DIR/checklist_bot-$(date -u +%Y%m%dT%H%M%SZ).db"
trap 'rm -f "$backup"' EXIT # a failed backup leaves nothing behind
# SQLite's online backup: consistent even while the bot writes. It waits up to 10 seconds
# for a write in progress instead of failing at once.
sqlite3 -cmd ".timeout 10000" "$database" ".backup '$backup'"
if [ "$(sqlite3 "$backup" 'PRAGMA integrity_check;')" != "ok" ]; then
    echo "The backup failed SQLite's integrity check." >&2
    exit 1
fi
gzip "$backup"
# -mtime +N means at least N+1 whole days old.
find "$BACKUP_DIR" -name 'checklist_bot-*.db.gz' -mtime "+$((KEEP_DAYS - 1))" -delete
echo "Backed up to $backup.gz"
