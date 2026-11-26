#!/usr/bin/env bash
# The gate before a commit: every check of the repo; exit 0 only if all pass.
#   tests/gate.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 2
fail=0
step() { echo "== $1"; shift; "$@" || { echo "GATE FAIL: $*"; fail=1; }; }
step "compile" python3 -I -m py_compile ghboard/*.py bin/gh-board tests/run.py tests/mutate.py tests/fake-gh
find "$REPO" -name __pycache__ -prune -exec rm -rf {} +
step "tests" python3 -I tests/run.py
step "mutants" python3 -I tests/mutate.py
step "privacy self-test" tests/privacy.sh
step "privacy of every tracked file" tools/privacy-check.sh --tree
[ $fail = 0 ] && echo "gate: all passed" || echo "gate: FAILED"
exit $fail
