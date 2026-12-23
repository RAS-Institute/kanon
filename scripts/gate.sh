#!/usr/bin/env bash
# The gate (docs/ARCHITECTURE.md section 7). Runs every check in order and stops at the first
# failure. CI runs this same script; a check is never skipped to get a change through.
set -euo pipefail

cd "$(dirname "$0")/.."

# Coverage bar for the modules that hold the rules: services, selectors, coverage and the
# catalogue package. The overall bar (85 %) is `fail_under` in pyproject.toml.
readonly CORE_COVERAGE_FLOOR=90
readonly CORE_MODULES='*/services.py,*/services/*,*/selectors.py,*/kanon/matching/coverage.py,src/kanon_catalogue/*'

step() {
    printf '\n==> %s\n' "$1"
}

# Settings come from KANON_* environment variables (.env.example lists them). mypy's Django
# plugin, the migration check and the tests all import the settings, so any variable the caller
# has not set takes its development value from .env.example. CI sets its own database URL.
while IFS='=' read -r name value; do
    if [[ -z "${!name:-}" ]]; then
        export "$name=$value"
    fi
done < <(grep -E '^KANON_[A-Z_]+=' .env.example)

step "ruff format --check"
uv run ruff format --check

step "ruff check"
uv run ruff check

step "mypy --strict"
uv run mypy

step "exception attributes are read"
# docs/ARCHITECTURE.md section 8: an exception carries an attribute only if code reads it or a test
# asserts it. Vulture matches by name and cannot tell; this check asks mypy.
uv run python scripts/check_exception_attributes.py

step "vulture"
uv run vulture

step "pylint duplicate-code: src (6 lines)"
uv run pylint --min-similarity-lines=6 src

step "pylint duplicate-code: tests (12 lines)"
uv run pylint --min-similarity-lines=12 tests

step "import-linter"
uv run lint-imports

step "deptry"
uv run deptry .

step "pip-audit"
requirements="$(mktemp)"
trap 'rm -f "$requirements"' EXIT
uv export --frozen --format requirements-txt --no-emit-project --all-groups --quiet \
    --output-file "$requirements"
# Accepted on 2026-12-22, until a fixed Pillow is released: CVE-2026-137940 is in
# Pillow's ImageMath, which no installed package but Pillow itself uses, and the PDF exporter,
# which brings Pillow in through WeasyPrint, loads only the bundled fonts, never an image.
uv run pip-audit --strict --disable-pip --require-hashes --requirement "$requirements" \
    --ignore-vuln CVE-2026-137940

step "gitleaks (working tree)"
gitleaks dir . --config .gitleaks.toml --no-banner --redact

step "catalogue bundle"
uv run kanon catalogue validate catalogue/nis2

step "djlint"
uv run djlint src --check --lint

step "templates: autoescaping stays on"
# docs/ARCHITECTURE.md section 8. djlint has no rule for these; kanon.web.safe is the only way to
# mark a string safe, and it is Python, so no template needs them. `{% filter safe %}` applies the
# same filter to a block, so it is refused with the pipe form.
readonly autoescape_off='\|[[:space:]]*safe(seq)?\b|\{%-?[[:space:]]*filter[[:space:]]+safe(seq)?\b|\{%-?[[:space:]]*autoescape[[:space:]]+off'
if find src -type d -name templates -print0 | xargs -0 grep -rnE "$autoescape_off"; then
    echo "Templates may not switch autoescaping off (|safe, |safeseq, {% filter safe %}," \
        "autoescape off);" \
        "mark a string safe only in kanon.web.safe (docs/ARCHITECTURE.md section 8)." >&2
    exit 1
fi

step "python: autoescaping stays on"
# docs/ARCHITECTURE.md section 8, the routes ruff's banned-API rule cannot see: `__html__`, and
# `autoescape` other than True. A syntax-tree check, not a text search.
uv run python scripts/check_autoescape.py src

step "makemigrations --check"
uv run python manage.py makemigrations --check --dry-run

step "pytest with coverage"
KANON_ENV=test uv run pytest --cov --cov-report=term tests

step "coverage of core modules >= ${CORE_COVERAGE_FLOOR} %"
uv run coverage report --include="$CORE_MODULES" --fail-under="$CORE_COVERAGE_FLOOR"

printf '\nGate passed.\n'
