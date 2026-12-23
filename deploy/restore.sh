#!/usr/bin/env bash
# Restore a backup made by deploy/backup.sh into an empty installation:
# deploy/restore.sh <backup directory>
#
# It refuses a backup that is damaged, an installation where `web` or the worker runs, and one
# that holds anything: it never replaces data. deploy/RUNBOOK.md says how to empty one.
#
# A backup holds the API tokens and the sessions of its day, also those withdrawn since. All of them
# are ended before the restored database gets the name under which Kanon looks for it, so that Kanon
# cannot start on it earlier, whatever fails and whatever the operator does next.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <backup directory>" >&2
    exit 2
fi
backup="$(realpath "$1")"
cd "$(dirname "$0")"

refuse() {
    echo "Not restored: $1" >&2
    exit 1
}

# query DATABASE SQL
query() {
    docker compose exec -T db psql --username kanon --dbname "$1" --no-psqlrc --quiet \
        --tuples-only --no-align --set ON_ERROR_STOP=1 --command "$2"
}

in_web() {
    docker compose run --rm --no-deps -T web "$@"
}

(cd "$backup" && sha256sum --check --strict --quiet SHA256SUMS) ||
    refuse "the backup in $backup is incomplete or damaged."
running="$(docker compose ps --status running --quiet web worker)"
[[ -z "$running" ]] || refuse "stop Kanon first (docker compose stop web worker)."
docker compose up --detach --wait db
tables="$(query kanon "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")"
[[ "$tables" == 0 ]] || refuse "the database is not empty."
files="$(in_web find /var/lib/kanon/media -mindepth 1 -print -quit)"
[[ -z "$files" ]] || refuse "the media directory is not empty."

# The files first: the database goes in as one transaction, so if anything fails, there is no
# database that looks restored.
in_web tar --extract --directory /var/lib/kanon/media <"$backup/media.tar"
query postgres "ALTER DATABASE kanon RENAME TO kanon_restoring"
docker compose exec -T db pg_restore --username kanon --dbname kanon_restoring --exit-on-error \
    --single-transaction <"$backup/database.dump"
# `sed` drops the log lines (JSON) that every management command writes as it starts.
# shellcheck disable=SC2016 # expanded in the container, which knows the address
if ! in_web sh -c 'KANON_DATABASE_URL="${KANON_DATABASE_URL%/kanon}/kanon_restoring" \
    exec python manage.py endaccess' | sed '/^{/d'; then
    echo "The restore FAILED: the API tokens and sessions in the backup could not be ended. Kanon" \
        "does not start on what is there now. Empty the installation and start again" \
        "(deploy/RUNBOOK.md, \"Restoring a backup\")." >&2
    exit 1
fi
query postgres "ALTER DATABASE kanon_restoring RENAME TO kanon"

# Every row that names a file has it and every file has its row, unless they were already apart in
# the installation that was backed up.
rows="$(query kanon "SELECT o.public_id || '/' || named.storage_name
    FROM (SELECT organisation_id, storage_name FROM documents_document
          UNION ALL SELECT organisation_id, storage_name FROM reports_pdfrendering
          WHERE storage_name <> '') AS named
    JOIN accounts_organisation o ON o.id = named.organisation_id" | sort)"
files="$(in_web find /var/lib/kanon/media -type f -printf '%P\n' | sort)"
differences="$(diff <(echo "$rows") <(echo "$files"))" || true
if [[ -n "$differences" ]]; then
    echo "Restored, with nobody logged in and no API token that works. But the database names files" \
        "that are missing (<), or there are files that it does not name (>):" >&2
    echo "$differences" >&2
    echo "deploy/RUNBOOK.md, \"Restoring a backup\", says what to do about them." >&2
    exit 1
fi
echo "Restored. Every file is there. Nobody is logged in, and no API token works."
