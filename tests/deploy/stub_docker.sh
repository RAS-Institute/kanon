#!/usr/bin/env bash
# Stands in for `docker` in test_scripts.py: answers what the scripts of deploy/ ask of a stack
# that runs and is well. A command that contains $STUB_FAILS fails instead.
echo "$*" >>"${STUB_LOG:-/dev/null}"
if [[ -n "${STUB_FAILS:-}" && "$*" == *"$STUB_FAILS"* ]]; then
    echo "stub: refused" >&2
    exit 1
fi
case "$*" in
    *"ps --status running --services"*) printf 'web\nworker\n' ;;
    *"port web 8000") echo 127.0.0.1:1 ;;
    *"printenv KANON_ALLOWED_HOSTS") echo kanon.example.org ;;
    *"max(id)"*) echo 7 ;;
    *"FROM pg_tables"*) echo 0 ;;
    *"count(*)"*) echo 1 ;;
esac
