#!/bin/sh
# Scheduled pg_dump with retention. Runs inside the `backup` service (docker-compose.backup.yml).
#   BACKUP_INTERVAL_S   seconds between dumps (default 86400, daily)
#   BACKUP_KEEP         dumps to keep (default 14)
# Dumps go to /backups (a volume or host folder). Copy that folder off the host (object storage with versioning
# and a retention lock is best): a backup on the same disk as the database does not survive losing that disk.
set -eu
: "${PGHOST:=db}" "${PGUSER:=dow}" "${PGDATABASE:=dow}"
INTERVAL="${BACKUP_INTERVAL_S:-86400}"
KEEP="${BACKUP_KEEP:-14}"
export PGHOST PGUSER PGDATABASE
while true; do
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  tmp="/backups/.dow-${stamp}.dump.partial"
  if pg_dump -Fc -f "$tmp"; then
    mv "$tmp" "/backups/dow-${stamp}.dump"
    sha256sum "/backups/dow-${stamp}.dump" > "/backups/dow-${stamp}.dump.sha256"
    echo "{\"event\":\"backup.ok\",\"file\":\"dow-${stamp}.dump\",\"bytes\":$(wc -c < "/backups/dow-${stamp}.dump")}"
    # keep the newest $KEEP dumps (and their checksums)
    ls -1 /backups/dow-*.dump 2>/dev/null | sort -r | tail -n +"$((KEEP + 1))" | while read -r old; do
      rm -f "$old" "$old.sha256"
    done
  else
    rm -f "$tmp"
    echo "{\"event\":\"backup.failed\",\"stamp\":\"${stamp}\"}" >&2
  fi
  sleep "$INTERVAL"
done
