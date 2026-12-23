#!/usr/bin/env bash
# Prints every suppression a branch adds against <base>, with file and line, for the reviewer to
# audit (docs/ARCHITECTURE.md section 7):
# - added lines that contain `# noqa`, `# type: ignore`, `# pragma: no cover` or
#   `pylint: disable`, in any letter case and spacing that the tools themselves accept;
# - every added line of vulture_allowlist.py;
# - the whole diff of pyproject.toml, which holds the configuration-level suppressions
#   (ruff per-file-ignores, vulture excludes and ignore_names, import-linter ignore_imports,
#   deptry ignores, coverage omits).
#
# Usage: scripts/suppressions.sh <base>
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 <base>" >&2
    exit 2
fi

readonly base="$1"
# Matched against the lower-cased line: ruff accepts `#NOQA:S602` as well as `# noqa: S602`.
readonly pattern='#[[:space:]]*noqa|#[[:space:]]*type:[[:space:]]*ignore|#[[:space:]]*pragma:[[:space:]]*no[[:space:]]+cover|pylint:[[:space:]]*disable'

git diff --unified=0 --no-color "${base}...HEAD" | awk -v pattern="$pattern" '
    /^\+\+\+ / {
        file = substr($0, 5)
        sub(/^b\//, "", file)
        next
    }
    /^@@ / {
        # Hunk header: @@ -old[,n] +new[,n] @@
        split($3, range, ",")
        line = substr(range[1], 2) + 0
        next
    }
    /^\+/ {
        text = substr($0, 2)
        if (file == "vulture_allowlist.py" || tolower(text) ~ pattern) {
            printf "%s:%d: %s\n", file, line, text
        }
        line++
    }
'

if ! git diff --quiet "${base}...HEAD" -- pyproject.toml; then
    printf '\n== pyproject.toml changed: its whole diff follows (configuration-level suppressions) ==\n'
    git diff --no-color "${base}...HEAD" -- pyproject.toml
fi
