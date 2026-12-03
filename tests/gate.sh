#!/usr/bin/env bash
# The gate before a commit: every check of the repo; exit 0 only if all pass.
#   tests/gate.sh
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 2
fail=0
step() { echo "== $1"; shift; "$@" || { echo "GATE FAIL: $*"; fail=1; }; }
step "compile" python3 -I -m py_compile plugin/ghboard/*.py plugin/bin/gh-board plugin/scripts/guard.py \
	lib/ghboard_install.py tests/run.py tests/mutate.py tests/fake-gh tests/installer-mutants.py
step "shell syntax" bash -c 'for f in "$@"; do bash -n "$f" || exit 1; done' _ install.sh uninstall.sh \
	tests/gate.sh tests/privacy.sh tests/installer-e2e.sh tests/installer-killsweep.sh
find "$REPO" -name __pycache__ -prune -exec rm -rf {} +
step "tests" python3 -I tests/run.py
step "mutants" python3 -I tests/mutate.py
# the installer against the real claude CLI, in a sandbox (minutes); tests/installer-mutants.py
# takes hours and is run before a release (README, Tests)
step "installer e2e" tests/installer-e2e.sh
step "installer kill sweep" tests/installer-killsweep.sh
step "privacy self-test" tests/privacy.sh
step "privacy of every tracked file" tools/privacy-check.sh --tree
[ $fail = 0 ] && echo "gate: all passed" || echo "gate: FAILED"
exit $fail
