#!/usr/bin/env bash
# The production stack, tested whole: scripts/stack_test.sh
#
# Builds the image, brings the stack of deploy/ up as deploy/RUNBOOK.md does, with a fake in place
# of the embedding model, runs deploy/check.sh and the acceptance story over HTTP
# (tests/stack/walkthrough.py), backs up, restores into an empty stack, and tells the story again
# there. CI runs it as a job of its own; it needs Docker, uv and curl, and is not part of the gate,
# because it takes minutes.
#
# It touches only the Compose project below, which it removes at the end, volumes included.
# KEEP_STACK=1 leaves it running.
set -euo pipefail

cd "$(dirname "$0")/.."
repository="$PWD"

# Exported settings, of a development shell for instance, would override the env file's.
unset "${!KANON_@}"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-kanon-stack-test}"
export COMPOSE_FILE="$repository/deploy/docker-compose.yml:$repository/tests/stack/compose.yml"
work="$(mktemp --directory)"
export COMPOSE_ENV_FILES="$work/env"

step() {
    printf '\n==> %s (%d s)\n' "$1" "$SECONDS"
}

fail() {
    echo "FAILED: $1" >&2
    exit 1
}

# must_fail WHAT TEXT COMMAND...: the command fails, and says TEXT.
must_fail() {
    local what="$1" text="$2" output
    shift 2
    if output="$("$@" 2>&1)"; then
        fail "$what succeeded"
    fi
    [[ "$output" == *"$text"* ]] || fail "$what failed for another reason: $output"
    echo "refused: $what"
}

finish() {
    local status=$?
    if ((status != 0)); then
        docker compose ps --all || true
        docker compose logs --tail 40 || true
    fi
    if [[ -z "${KEEP_STACK:-}" ]]; then
        docker compose down --volumes --remove-orphans --timeout 5 || true
        docker image rm "kanon:$COMPOSE_PROJECT_NAME" >/dev/null || true
        rm -rf "$work"
    fi
    exit "$status"
}

manage() {
    # Without the log lines (JSON) that every management command writes as it starts.
    docker compose exec -T web python manage.py "$@" | sed '/^{/d'
}

walkthrough() {
    uv run --frozen python -m tests.stack.walkthrough \
        "http://$(docker compose port web 8000)" "$work" "$@"
}

step "the published example starts nothing"
for name in KANON_VERSION KANON_ALLOWED_HOSTS KANON_SECRET_KEY KANON_FERNET_KEY KANON_DB_PASSWORD; do
    # Every other value filled in, so that this one alone is what stops it.
    sed "/^$name=/!s/=\$/=filled-in/" deploy/.env.example >"$work/example"
    must_fail "an empty $name" "$name" docker compose --env-file "$work/example" config --quiet
done

random_key() {
    head --bytes 32 /dev/urandom | base64 | tr '+/' '-_'
}
sed --regexp-extended \
    -e '/^KANON_(SECRET_KEY|FERNET_KEY|DB_PASSWORD)=/d' \
    -e "s|^KANON_VERSION=.*|KANON_VERSION=$COMPOSE_PROJECT_NAME|" \
    -e "s|^KANON_ALLOWED_HOSTS=.*|KANON_ALLOWED_HOSTS=kanon.example.org,127.0.0.1|" \
    -e "s|^KANON_HTTP_PORT=.*|KANON_HTTP_PORT=0|" \
    deploy/.env.example >"$COMPOSE_ENV_FILES"
{
    echo "KANON_SECRET_KEY=$(random_key)$(random_key)"
    echo "KANON_FERNET_KEY=$(random_key)"
    echo "KANON_DB_PASSWORD=$(random_key | tr --delete --complement 'a-zA-Z0-9')"
} >>"$COMPOSE_ENV_FILES"
STACK_TEST_PASSWORD="$(random_key)"
export STACK_TEST_PASSWORD
trap finish EXIT

step "build"
docker compose build web
[[ "$(docker compose run --rm --no-deps -T web id -u)" != 0 ]] || fail "the image runs as root"
must_fail "a compiler in the image" "" \
    docker compose run --rm --no-deps -T web sh -c 'for name in cc gcc g++ clang make; do command -v "$name" && exit 0; done; exit 1'
docker image history --no-trunc --format '{{.CreatedBy}}' "kanon:$COMPOSE_PROJECT_NAME" >"$work/history"
if grep --quiet --fixed-strings --file=<(sed -nE 's/^KANON_(SECRET_KEY|FERNET_KEY|DB_PASSWORD)=//p' \
    "$COMPOSE_ENV_FILES") "$work/history"; then
    fail "a secret is in the image's history"
fi

step "a database without migrations, and then with them"
must_fail "web on an empty database" "lacks migrations" docker compose run --rm -T web
must_fail "the worker on an empty database" "lacks migrations" docker compose run --rm -T worker
docker compose run --rm -T web python manage.py migrate --verbosity 0
query() {
    docker compose exec -T db psql --username kanon --dbname kanon --tuples-only --no-align \
        --command "$1"
}
query "INSERT INTO django_migrations (app, name, applied) VALUES ('kanon', '9999_newer', now())"
must_fail "web on a newer database" "kanon.9999_newer" docker compose run --rm -T web
query "DELETE FROM django_migrations WHERE name = '9999_newer'"

step "first users and the model provider, as in the runbook"
docker compose up --detach --wait
DJANGO_SUPERUSER_PASSWORD="$STACK_TEST_PASSWORD" \
    docker compose exec -T --env DJANGO_SUPERUSER_PASSWORD web \
    python manage.py createsuperuser --no-input --email administrator@example.org
for user in "validator@example.org --staff --validator" "reviewer@example.org"; do
    # shellcheck disable=SC2086 # the options are separate words
    printf '%s\n%s\n' "$STACK_TEST_PASSWORD" "$STACK_TEST_PASSWORD" | manage createuser $user
done
manage bootstrap_local_inference --base-url http://inference:8080/v1

step "nothing but the proxy's port reaches web, and nothing of the stack is writable but its volumes"
[[ "$(docker compose port web 8000)" == 127.0.0.1:* ]] || fail "web is published beyond loopback"
for service in worker db inference; do
    container="$(docker compose ps --quiet "$service")"
    [[ -z "$(docker port "$container")" ]] || fail "$service is published"
done
[[ "$(docker network inspect --format '{{.Internal}}' "${COMPOSE_PROJECT_NAME}_backend")" == true ]] ||
    fail "the backend network has a way out"
web_addresses="$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' \
    "$(docker compose ps --quiet web)")"
for service in worker inference; do
    for address in $web_addresses; do
        must_fail "$service connecting to web at $address" "Error" docker compose exec -T "$service" \
            python -c "import socket; socket.create_connection(('$address', 8000), timeout=3)"
    done
done
# The database's image has no Python. The same command first reaches a port that is open, so that its
# failures below are those of the connection.
connect_from_db() {
    docker compose exec -T db timeout 3 bash -c "exec 3<>/dev/tcp/$1/$2 && echo connected"
}
[[ "$(connect_from_db inference 8080)" == connected ]] || fail "the database container cannot connect"
for address in $web_addresses; do
    must_fail "db connecting to web at $address" "" connect_from_db "$address" 8000
done
for service in web worker db inference; do
    must_fail "writing to the root filesystem of $service" "Read-only" \
        docker compose exec -T "$service" sh -c 'echo x >/etc/written'
    capabilities="$(docker compose exec -T "$service" sh -c 'grep CapBnd /proc/1/status')"
    [[ "$capabilities" == *0000000000000000 ]] || fail "$service holds capabilities: $capabilities"
done

step "the acceptance story"
walkthrough set-up
walkthrough story first
walkthrough log-in
deploy/check.sh
for service in web worker; do
    peak="$(docker compose exec -T "$service" cat /sys/fs/cgroup/memory.peak)"
    echo "$service has used at most $((peak / 1024 / 1024)) MB"
done

step "a backup, and one that goes wrong"
backups="$work/backups"
# As in the middle of an upgrade: the settings name the next version already, whose image is built.
docker image tag "kanon:$COMPOSE_PROJECT_NAME" "kanon:$COMPOSE_PROJECT_NAME-next"
docker compose stop web worker
KANON_VERSION="$COMPOSE_PROJECT_NAME-next" deploy/backup.sh "$backups"
[[ -z "$(docker compose ps --status running --quiet web worker)" ]] ||
    fail "the backup started what was stopped"
docker image rm "kanon:$COMPOSE_PROJECT_NAME-next" >/dev/null
docker compose start web worker
grep --quiet --fixed-strings "its image was kanon:$COMPOSE_PROJECT_NAME." "$backups"/kanon-*/README.txt ||
    fail "the backup does not name the version it belongs to"
rm -r "$backups"/kanon-*
# Both are still starting: they must stop at once then too, not after the worker's two minutes.
before=$SECONDS
deploy/backup.sh "$backups"
((SECONDS - before < 60)) || fail "the backup waited for a service that was starting"
backup="$(echo "$backups"/kanon-*)"
[[ -f "$backup/database.dump" && "$(stat --format %a "$backup")" == 700 ]] || fail "no private backup"
[[ "$(docker compose ps --status running --quiet web worker | wc -l)" == 2 ]] ||
    fail "web or the worker is down after the backup"
docker compose stop db
must_fail "a backup without its database" "The backup FAILED" deploy/backup.sh "$backups"
[[ "$(ls -A "$backups")" == ".lock
$(basename "$backup")" ]] || fail "a failed backup left something: $(ls -A "$backups")"
docker compose up --detach --wait
walkthrough verify first
walkthrough access works

step "restore into an empty stack"
must_fail "a restore while Kanon runs" "stop Kanon first" deploy/restore.sh "$backup"
docker compose stop web worker
must_fail "a restore over data" "the database is not empty" deploy/restore.sh "$backup"
docker compose down --volumes
cp -r "$backup" "$work/damaged"
truncate --size=-1 "$work/damaged/media.tar"
must_fail "a restore of a damaged backup" "incomplete or damaged" deploy/restore.sh "$work/damaged"
# An invalid setting, which only Kanon's own command reads: the last step of the restore fails.
must_fail "a restore that cannot end the old access" "The restore FAILED" \
    env KANON_FERNET_KEY=broken deploy/restore.sh "$backup"
must_fail "web after a failed restore" 'database "kanon" does not exist' \
    docker compose run --rm -T web
docker compose down --volumes
deploy/restore.sh "$backup"
docker compose up --detach --wait
deploy/check.sh
walkthrough access refused

step "everything is there again, and the acceptance story runs on it"
walkthrough verify first
walkthrough story second

step "check.sh sees what is wrong"
cat >"$work/debug.yml" <<'DEBUG'
services:
  web:
    environment: { KANON_ENV: development, KANON_DEBUG: "1" }
DEBUG
COMPOSE_FILE="$COMPOSE_FILE:$work/debug.yml" docker compose up --detach --wait web
docker compose stop worker inference
if report="$(WORKER_TIMEOUT_SECONDS=5 deploy/check.sh 2>&1)"; then
    fail "check.sh accepts a broken stack"
fi
echo "$report"
for line in "ok      Kanon answers" "FAILED  it runs in production mode" "FAILED  the worker" \
    "FAILED  the active embedding model"; do
    [[ "$report" == *"$line"* ]] || fail "check.sh does not say: $line"
done

step "done"
