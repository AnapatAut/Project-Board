#!/usr/bin/env bash
# gh-board uninstaller, per project directory. Dry run unless --apply.
# Removes only what the gh-board installer added; files the project put in .claude/gh-board stay.
#   ./uninstall.sh [--apply] <target-dir>
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec python3 -I "$here/lib/ghboard_install.py" uninstall "$@"
