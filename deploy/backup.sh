#!/usr/bin/env bash
# Back up Kanon: deploy/backup.sh <directory>
#
# Writes <directory>/kanon-<UTC time>/ with the database (pg_dump, custom format), the stored
# files (tar) and their hashes. The directory appears under that name only once it is complete.
# There are three outcomes:
#
# - exit status 0, "Backed up to ...": the backup is complete, and what ran before runs again;
# - another status, "The backup FAILED.": nothing is left of the attempt;
# - another status, "Backed up to ..." and "Kanon did not start again": the backup is complete and
#   good, but Kanon is down.
#
# `web` and the worker write and delete files (uploads, and PDF reports), so both are stopped
# meanwhile: the database and the files then match. They first finish the requests and the job they
# have begun. A request that takes over 30 seconds more is cut off. So is a job that takes over two
# minutes, which is taken up again afterwards.
#
# The backup holds personal data and confidential documents, and is readable by its owner only.
# It does not hold deploy/.env, nor the encryption key in it (deploy/RUNBOOK.md, Backup).
set -euo pipefail
umask 077

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <directory>" >&2
    exit 2
fi
mkdir -p "$1"
target="$(realpath "$1")"
cd "$(dirname "$0")"

exec 9>"$target/.lock"
if ! flock --nonblock 9; then
    echo "Another backup into $target is running." >&2
    exit 1
fi

name="kanon-$(date --utc +%Y%m%dT%H%M%SZ)"
# What a backup that was killed left behind; the lock says that none is running.
rm -rf "$target"/.partial-*
partial="$target/.partial-$name"
were_running=()

finish() {
    local status=$?
    if ((status != 0)); then
        rm -rf "$partial"
        echo "The backup FAILED." >&2
    fi
    if ((${#were_running[@]} > 0)) && ! docker compose up --detach --wait \
        --no-recreate --no-deps "${were_running[@]}"; then
        echo "Kanon did not start again: see 'docker compose logs web worker'." >&2
        status=1
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 1' INT TERM HUP

# The image of the container, not of the settings: during an upgrade those name the new version
# already, and the database is still the old one's.
image="$(docker compose ps --all --format '{{.Image}}' web)"
# Asked on a line of its own, so that a question Docker does not answer ends the script. Compose
# prints an empty line when neither runs.
running="$(docker compose ps --status running --services web worker)"
mapfile -t were_running < <(grep . <<<"$running")

mkdir "$partial"
if ((${#were_running[@]} > 0)); then
    docker compose stop "${were_running[@]}"
fi
docker compose exec -T db pg_dump --username kanon --format custom kanon >"$partial/database.dump"
docker compose run --rm --no-deps -T web \
    tar --create --directory /var/lib/kanon/media . >"$partial/media.tar"
cat >"$partial/README.txt" <<README
A backup of Kanon, made while its image was ${image:-unknown: there was no web container}.
It holds personal data and confidential documents.
To restore it: deploy/RUNBOOK.md, "Restoring a backup".
It does not hold the settings file deploy/.env. Without the KANON_FERNET_KEY of that file, the
API keys of model providers in this backup cannot be read and must be entered again.
README
(cd "$partial" && sha256sum database.dump media.tar README.txt >SHA256SUMS)
sync --file-system "$partial"
mv --no-target-directory "$partial" "$target/$name"
echo "Backed up to $target/$name"
