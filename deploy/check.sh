#!/usr/bin/env bash
# Check a running installation: run it after installing, upgrading or restoring. It exits with 1
# if any check fails. It is not a monitor: it queues a job and makes a real call to the embedding
# model, and a model that does not answer is taken out of service, as by the button "Test
# connection" (docs/model-providers.md). A monitor should ask /healthz.
set -euo pipefail

cd "$(dirname "$0")"

# How long the worker may take to come to the job: it runs one at a time, and a large PDF report
# takes over a minute.
readonly WORKER_TIMEOUT_SECONDS="${WORKER_TIMEOUT_SECONDS:-300}"

failures=0

check() {
    local name="$1"
    shift
    if "$@"; then
        echo "ok      $name"
    else
        echo "FAILED  $name"
        failures=$((failures + 1))
    fi
}

# A page, as the reverse proxy on this machine asks for it.
page() {
    curl --silent --show-error --max-time 15 --header "Host: $host" "http://$address$1"
}

serves_requests() {
    [[ "$(page /healthz)" == '{"status": "ok"'* ]]
}

debug_is_off() {
    # With DEBUG on, Django explains a missing page and lists every route.
    local answer
    answer="$(page /no-such-page)" && [[ -n "$answer" && "$answer" != *"DEBUG = True"* ]] &&
        [[ "$(docker compose exec -T web printenv KANON_ENV)" == production ]]
}

query() {
    docker compose exec -T db psql --username kanon --dbname kanon --no-psqlrc --quiet \
        --tuples-only --no-align --set ON_ERROR_STOP=1 --command "$1"
}

# The job that deletes expired failed logins; the worker runs it every five minutes anyway.
# Only a job newer than the last one counts, so an answer from before is not taken for one now.
worker_runs_a_job() {
    # `set -e` is off in here (see `check`), so each command says itself what its failure means.
    local task=accounts.forget_expired_attempts last deadline output finished
    last="$(query "SELECT coalesce(max(id), 0) FROM procrastinate_jobs")" || return 1
    if ! output="$(docker compose exec -T web python manage.py procrastinate defer "$task" \
        '{"timestamp": 0}' 2>&1)"; then
        echo "$output" >&2
        return 1
    fi
    deadline=$((SECONDS + WORKER_TIMEOUT_SECONDS))
    while ((SECONDS < deadline)); do
        finished="$(query "SELECT count(*) FROM procrastinate_jobs WHERE id > $last
            AND task_name = '$task' AND status = 'succeeded'")" || return 1
        if ((finished > 0)); then
            return 0
        fi
        sleep 1
    done
    return 1
}

embedding_model_answers() {
    # Without the log lines (JSON) that every management command writes as it starts.
    docker compose exec -T web python manage.py check_embed_model | sed '/^{/d'
}

if ! address="$(docker compose port web 8000)" ||
    ! host="$(docker compose exec -T web printenv KANON_ALLOWED_HOSTS)"; then
    echo "FAILED  the web container is not running" >&2
    exit 1
fi
host="${host%%,*}"

check "Kanon answers on $address and reaches its database" serves_requests
check "it runs in production mode, with DEBUG off" debug_is_off
check "the worker runs jobs" worker_runs_a_job
check "the active embedding model answers its connection test" embedding_model_answers

if ((failures > 0)); then
    echo "$failures of 4 checks failed." >&2
    exit 1
fi
