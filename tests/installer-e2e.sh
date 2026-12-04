#!/usr/bin/env bash
# End-to-end test of install.sh / uninstall.sh in a sandbox, with the real `claude` CLI.
# Ported from devproc's installer test (MIT). Uses a throwaway CLAUDE_CONFIG_DIR, HOME and
# target dirs under a temp dir, hermetic git, and no login or token: the real ~/.claude,
# ~/.claude.json, ~/.config/gh-board and real projects are never touched.
#   tests/installer-e2e.sh            exit 0 = every check passed
#   E2E_FAIL_FAST=1 tests/installer-e2e.sh   stop at the first failed check (used by installer-mutants.py)
set -euo pipefail
REAL_SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d -t gh-board-e2e-XXXXXX)"
trap 'chmod -R u+rwX "$T" 2>/dev/null; rm -rf "$T"' EXIT  # u+rX too: a failed check can leave a folder at mode 000
# run against a throwaway copy, so the upgrade test can change the version
cp -r "$REAL_SRC" "$T/src"
SRC="$T/src"
if git -C "$T" rev-parse --git-dir >/dev/null 2>&1; then
  echo "installer-e2e: the temp dir $T is inside a git work tree; set TMPDIR to a folder outside any repo"; exit 2
fi
# nothing of the session this may run in (its ids, sockets, tokens) reaches the claude calls below
for v in $(compgen -e | grep -E '^(CLAUDE|ANTHROPIC)'); do unset "$v"; done
unset GH_TOKEN GITHUB_TOKEN GH_BOARD_FAILPOINT GH_BOARD_CLI_TIMEOUT
export CLAUDE_CONFIG_DIR="$T/cfg" HOME="$T/home" DISABLE_AUTOUPDATER=1
mkdir -p "$CLAUDE_CONFIG_DIR" "$HOME"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
# no global ignore file either (git reads ~/.config/git/ignore even without a global config)
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.excludesFile GIT_CONFIG_VALUE_0=/dev/null
BASE="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$SRC/plugin/.claude-plugin/plugin.json")"
fails=0
ok()   { echo "ok   $*"; }
bad()  { echo "BAD  $*"; fails=$((fails+1)); if [ -n "${E2E_FAIL_FAST:-}" ]; then exit 1; fi; }
check() { local name="$1"; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
# every path under $1 with its type and mode, every file's hash, and the git exclude file
snap() { (cd "$1" && find . -path ./.git/objects -prune -o -printf '%y %m %p\n' | sort \
  && find . -path ./.git/objects -prune -o -type f -print0 | sort -z | xargs -0 -r sha256sum); cat "$1/.git/info/exclude" 2>/dev/null || true; }
inst() { "$SRC/install.sh" "$@"; }
uninst() { "$SRC/uninstall.sh" "$@"; }
mf() { python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]+"/.claude/gh-board/manifest.json"))[sys.argv[2]])' "$1" "$2"; }
setver() { python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["version"]=sys.argv[2]; open(p,"w").write(json.dumps(d))' "$SRC/plugin/.claude-plugin/plugin.json" "$1"; }
# folder Claude Code loads directory $1's gh-board plugin from (claude plugin list --json readFromFolder)
loaded() { local id; id="$(mf "$1" pluginId)"; (cd "$1" && claude plugin list --json) | python3 -I -c '
import json, os, sys
d = os.path.realpath(sys.argv[1])
for p in json.load(sys.stdin):
    if p["id"] == sys.argv[2] and os.path.realpath(p.get("projectPath", "")) == d:
        print(p.get("readFromFolder", "")); break' "$1" "$id"; }
# `claude plugin list --json` in $1 shows its gh-board plugin enabled, at local scope, for $1,
# read from snapshot $2, with no load errors
listed_local() { local id; id="$(mf "$1" pluginId)"; (cd "$1" && claude plugin list --json) | python3 -I -c '
import json, os, sys
d, want = os.path.realpath(sys.argv[1]), os.path.realpath(sys.argv[3])
ok = [p for p in json.load(sys.stdin) if p.get("id") == sys.argv[2] and p.get("scope") == "local"
      and os.path.realpath(p.get("projectPath", "")) == d]
sys.exit(0 if len(ok) == 1 and ok[0].get("enabled") is True and not ok[0].get("errors")
         and os.path.realpath(ok[0].get("readFromFolder", "")) == want else 1)' "$1" "$id" "$2"; }
# hooks.json a real session started in $1 reads. The sandbox has no login, so the session stops
# after Claude Code has loaded its plugins; the debug log records what it loaded.
session_hooks() { rm -rf "$CLAUDE_CONFIG_DIR/debug"; (cd "$1" && timeout 120 claude -p hi --debug </dev/null >/dev/null 2>&1) || true
  grep -h "Read hooks.json for plugin gh-board" "$CLAUDE_CONFIG_DIR"/debug/*.txt 2>/dev/null | sed 's/.*: //' | tail -1; }
registered() { claude plugin marketplace list --json | python3 -I -c 'import json,sys; [print(m["name"], m.get("path") or "") for m in json.load(sys.stdin)]'; }
reg_has() { registered | grep -q "^$1 "; }
reg_lacks() { local r; r="$(registered)" || return 1; ! printf '%s\n' "$r" | grep -q "^$1 "; }
mname() { printf 'gh-board-%s' "$(printf %s "$(realpath "$1")" | sha256sum | cut -c1-8)"; }
# gh-board install records in the sandbox registry: "<id> <scope> <projectPath>" per line; fails if unreadable
recs() { python3 -I -c '
import json, sys
import os
for k, v in json.load(open(sys.argv[1])).get("plugins", {}).items():
    if k.startswith("gh-board@"):
        for r in v: print(k, r.get("scope"), os.path.realpath(r["projectPath"]) if r.get("projectPath") else "")' "$CLAUDE_CONFIG_DIR/plugins/installed_plugins.json"; }
has_rec() { local r; r="$(recs)" || return 1; printf '%s\n' "$r" | grep -qxF "$1 local $(realpath -m "$2")"; }
lacks_rec() { local r; r="$(recs)" || return 1; ! printf '%s\n' "$r" | grep -qxF "$1 local $(realpath -m "$2")"; }
no_recs_at() { local r; r="$(recs)" || return 1; ! printf '%s\n' "$r" | grep -qF " local $(realpath -m "$1")" ; }
no_recs() { local r; r="$(recs)" || return 1; test -z "$r"; }
# a directory plus Claude Code's registry: what a dry run or a refusal must leave as it was
state() { snap "$1"; registered || echo "registry unreadable $RANDOM$RANDOM"; recs 2>/dev/null || echo "no install records file"; }
list_lacks_dir() { local r; r="$(cd "$1" && claude plugin list --json)" || return 1; ! printf '%s' "$r" | grep -qF "\"$1\""; }
# install.sh --apply $1 must exit 1 and print $2
refused() { local rc; set +e; "$SRC/install.sh" --apply "$1" > "$T/refuse.log" 2>&1; rc=$?; set -e; [ "$rc" = 1 ] && grep -qF -- "$2" "$T/refuse.log"; }
# fake claude in $T/fakebin: fail the call whose arguments start with the given words.
# "once": fail only the first such call. "after": run the real command first, then report failure
# (a step that did part of its work).
fake_fail() { local once="" after=""; while :; do case "$1" in once) once=1; shift ;; after) after=1; shift ;; *) break ;; esac; done
rm -f "$T/failed-once"; cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
case "\$*" in "$*"*) if [ -z "$once" ] || [ ! -e "$T/failed-once" ]; then touch "$T/failed-once"; if [ -n "$after" ]; then "$real" "\$@" >/dev/null 2>&1; fi; echo "simulated failure" >&2; exit 1; fi ;; esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"; }
# "k/N" of the last numbered step a run printed: a full run prints k = N
steps_done() { grep -oE '\[[0-9]+/[0-9]+\]' "$1" | tail -1 | tr -d '[]'; }
# dry run log $1 lists exactly the steps the applied run $2 did, all of them
same_steps() { local d a; d="$(steps_done "$1")"; a="$(steps_done "$2")"; [ -n "$d" ] && [ "$d" = "$a" ] && [ "${d%/*}" = "${d#*/}" ]; }
# file $1 exists and does not contain $2
lacks() { [ -f "$1" ] && ! grep -q -- "$2" "$1"; }
writable_in() { find "$1" -perm -u=w -print -quit; }
status_rc() { set +e; inst --status "$1" > "$T/status.log" 2>&1; local rc=$?; set -e; echo "$rc"; }
# run "$@" (an applied run), output to $1: it must stop part-way, exit 3, saying a rerun finishes it
stops() { local log="$1" rc; shift; set +e; "$@" > "$log" 2>&1; rc=$?; set -e; [ "$rc" = 3 ] && grep -q "safe to rerun" "$log"; }
wait_for() { for _ in $(seq 600); do [ -e "$1" ] && return 0; sleep 0.2; done; return 1; }
# number of the first step in a plan (on stdin) whose description matches the ERE $1
step_of() { grep -oE "\[[0-9]+/[0-9]+\] $1" | head -1 | sed 's/^\[\([0-9]*\)\/.*/\1/'; }


# ---- targets
P1="$T/p1"; mkdir -p "$P1"; git -C "$P1" init -q
P2="$T/p2"; mkdir -p "$P2"                       # not a git repo
P3="$T/p3"; mkdir -p "$P3/.claude"; git -C "$P3" init -q
echo '{"permissions":{"allow":["Bash(ls *)"]}}' > "$P3/.claude/settings.local.json"

echo "== p1: dry run writes nothing"
mkdir -p "$T/fakebin"; real="$(command -v claude)"
before="$(state "$P1")"
inst "$P1" > "$T/dry.log"
check "dry run: output says dry run" grep -q "dry run only" "$T/dry.log"
check "dry run: nothing changed, registry included" test "$before" = "$(state "$P1")"

echo "== p1: install"
inst --apply "$P1" > "$T/i1.log" || { cat "$T/i1.log"; bad "install exit"; }
check "manifest written" test -f "$P1/.claude/gh-board/manifest.json"
check "plugin enabled locally, under this directory's own marketplace" grep -q "\"gh-board@$(mname "$P1")\": true" "$P1/.claude/settings.local.json"
check "git exclude has gh-board block" grep -q "added by gh-board" "$P1/.git/info/exclude"
check "git status clean (all ignored)" test -z "$(git -C "$P1" status --porcelain)"
check "dry run listed every step the install did" same_steps "$T/dry.log" "$T/i1.log"
check "preflight smoke check ran" grep -q "ok: smoke check: the guard refuses .gh project item-delete 3. and lets .gh project list --owner o. through; gh-board --version prints $BASE" "$T/i1.log"
check "install: says to run /reload-plugins (or start a new session)" grep -q "^installed gh-board $BASE in .*\. Run /reload-plugins in open Claude Code sessions in this directory (or start a new session) to load it\.$" "$T/i1.log"
check "post-check ran" grep -q "post-check: gh-board@gh-board-[0-9a-f]* .* enabled for this directory, loaded from its own snapshot; snapshot matches the source and passes the smoke check" "$T/i1.log"
P1ID="$(mf "$P1" pluginId)"
D1="$P1/.claude/gh-board/dist/$BASE"
check "p1: the snapshot's gh-board runs --version" test "$("$D1/plugin/bin/gh-board" --version)" = "$BASE"
check "p1: claude plugin list shows it enabled at local scope, read from the snapshot" listed_local "$P1" "$D1/plugin"
check "p1: a debug session loads gh-board's hooks.json from the snapshot" test "$(session_hooks "$P1")" = "$D1/plugin/hooks/hooks.json"

echo "== p1: second install changes nothing"
before="$(state "$P1")"
inst --apply "$P1" > "$T/i2.log"
check "second install: already installed" grep -q "already installed" "$T/i2.log"
check "second install: nothing changed" test "$before" = "$(state "$P1")"

echo "== p1: --status names the board config bound to this directory's origin (read only)"
status_rc "$P1" > "$T/st.rc"
check "board line: no origin" test "$(cat "$T/st.rc")" = 0 -a -n "$(grep 'board: this directory has no github.com origin' "$T/status.log")"
git -C "$P1" remote add origin git@github.com:example-owner/example-repo.git
status_rc "$P1" > "$T/st.rc"
check "board line: no config bound" test "$(cat "$T/st.rc")" = 0 -a -n "$(grep 'board: no gh-board board config is bound to example-owner/example-repo' "$T/status.log")"
CFG="$HOME/.config/gh-board"; mkdir -p "$CFG"
printf '{"owner": "example-owner", "number": 3, "title": "T", "repo": "Example-Owner/example-repo", "project": "id-never-shown"}\n' > "$CFG/demo.json"
printf '{"repo": "other-owner/other-repo", "project": "id-never-shown"}\n' > "$CFG/other.json"
printf '{broken' > "$CFG/broken.json"; printf '[1, 2]\n' > "$CFG/never.json"
cfgsum="$(cd "$CFG" && sha256sum * | sha256sum)"
status_rc "$P1" > "$T/st.rc"
check "board line: names the bound board and its repo, exit 0" test "$(cat "$T/st.rc")" = 0 -a -n "$(grep -F 'board: demo (~/.config/gh-board/demo.json) is bound to example-owner/example-repo' "$T/status.log")"
check "board line: no id from a config is shown" lacks "$T/status.log" "id-never-shown"
check "board line: the configs are only read" test "$cfgsum" = "$(cd "$CFG" && sha256sum * | sha256sum)"
cp "$CFG/demo.json" "$CFG/demo2.json"
status_rc "$P1" > "$T/st.rc"
check "board line: two configs bound to the repo are both named" test "$(cat "$T/st.rc")" = 0 -a -n "$(grep 'more than one board config is bound to example-owner/example-repo: demo, demo2' "$T/status.log")"
chmod 000 "$CFG"
status_rc "$P1" > "$T/st.rc"
check "board line: an unreadable config folder is said, exit 0" test "$(cat "$T/st.rc")" = 0 -a -n "$(grep 'board: the board configs could not be read' "$T/status.log")"
chmod 755 "$CFG"; rm -rf "$HOME/.config"; git -C "$P1" remote remove origin

echo "== p1: files the project put in .claude/gh-board are project data"
mkdir -p "$P1/.claude/gh-board/notes"; echo "D-01" > "$P1/.claude/gh-board/notes/plan.txt"

echo "== p1: uninstall dry run writes nothing"
before="$(state "$P1")"
uninst "$P1" > "$T/ud.log"
check "uninstall dry run: nothing changed" test "$before" = "$(state "$P1")"

echo "== p1: uninstall"
uninst --apply "$P1" > "$T/u1.log" || { cat "$T/u1.log"; bad "uninstall exit"; }
check "project file kept" test -f "$P1/.claude/gh-board/notes/plan.txt"
check "manifest removed" test ! -e "$P1/.claude/gh-board/manifest.json"
check "plugin snapshots removed" test ! -e "$P1/.claude/gh-board/dist"
check "exclude kept for the kept project file" grep -qx "/.claude/gh-board/" "$P1/.git/info/exclude"
check "kept files not committable" test -z "$(git -C "$P1" status --porcelain)"
check "uninstall lists the kept project file" grep -q "notes/plan.txt" "$T/u1.log"
check "uninstall does not list snapshot files as kept" lacks "$T/u1.log" "dist/"
check "settings.local.json removed (the installer created it)" test ! -e "$P1/.claude/settings.local.json"
check "plugin record gone from registry" lacks_rec "$P1ID" "$P1"
check "marketplace gone from registry" reg_lacks "${P1ID#gh-board@}"

echo "== p0: install, then uninstall: the directory byte-identical to before"
P0="$T/p0"; mkdir -p "$P0"; git -C "$P0" init -q; echo "project" > "$P0/README.md"; printf '*.log\n' >> "$P0/.git/info/exclude"
git -C "$P0" add README.md; git -C "$P0" -c user.name=t -c user.email=t@t commit -q -m base
before="$(state "$P0")"
inst --apply "$P0" > "$T/i0.log" || { cat "$T/i0.log"; bad "p0 install exit"; }
check "p0: status healthy (exit 0)" test "$(status_rc "$P0")" = 0
uninst --apply "$P0" > "$T/u0.log" || { cat "$T/u0.log"; bad "p0 uninstall exit"; }
check "p0: after uninstall, directory byte-identical to before install, registry included" test "$before" = "$(state "$P0")"

echo "== p2: non-git directory"
inst --apply "$P2" > "$T/i3.log" || { cat "$T/i3.log"; bad "p2 install exit"; }
check "p2: note says not a git work tree" grep -q "not a git work tree" "$T/i3.log"
uninst --apply "$P2" > "$T/u3.log"
check "p2: directory empty again" test -z "$(ls -A "$P2")"

echo "== p3: an existing settings.local.json keeps the project's entries"
p3set="$(sha256sum < "$P3/.claude/settings.local.json")"
inst --apply "$P3" > "$T/i4.log" || { cat "$T/i4.log"; bad "p3 install exit"; }
check "p3: existing allow rule kept" grep -q 'Bash(ls \*)' "$P3/.claude/settings.local.json"
uninst --apply "$P3" > "$T/u4.log"
check "p3: pre-existing settings file kept" grep -q 'Bash(ls \*)' "$P3/.claude/settings.local.json"
check "p3: pre-existing settings file byte-identical to before install" test "$p3set" = "$(sha256sum < "$P3/.claude/settings.local.json")"

echo "== refusals"
mkdir -p "$T/fakehome"   # never the real home: a broken check would install into it
HOME="$T/fakehome" check "refuses \$HOME" refused "$T/fakehome" "refusing $(realpath "$T/fakehome"): gh-board is installed per project"
check "refuses /" refused / "refusing /: gh-board is installed per project"
check "refuses source dir" refused "$SRC" "refusing to install into the gh-board source itself"
check "refuses missing dir" refused "$T/nope" "target is not a directory"
PG="$T/pguard"; mkdir -p "$PG"; git -C "$PG" init -q
G="$SRC/plugin/scripts/guard.py"; B="$SRC/plugin/bin/gh-board"
cp -p "$G" "$T/guard.real"; cp -p "$B" "$T/gh-board.real"; chmod u+w "$G" "$B"
printf 'import sys\nsys.stdin.read()\n' > "$G"
check "a guard that lets a Project write through: install refused (smoke check failed)" refused "$PG" "smoke check failed on the source"
check "a guard that lets a Project write through: nothing written" test ! -e "$PG/.claude"
printf 'import json, sys\nsys.stdin.read()\nprint(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "x"}}))\n' > "$G"
check "a guard that refuses a Project read: install refused" refused "$PG" 'the guard did not let `gh project list --owner o` through'
check "a guard that refuses a Project read: nothing written" test ! -e "$PG/.claude"
cp -p "$T/guard.real" "$G"
printf '#!/bin/sh\necho 0.0.0-other\n' > "$B"
check "gh-board printing another version: install refused" refused "$PG" "printed '0.0.0-other'"
check "gh-board printing another version: nothing written" test ! -e "$PG/.claude"
cp -p "$T/gh-board.real" "$B"
echo "-- a guard that works in the source but not in the installed snapshot: the post-check stops the install"
before="$(state "$PG")"
{ printf 'import os, sys\nif "/.claude/gh-board/dist/" in os.path.realpath(__file__):\n    sys.stdin.read(); sys.exit(0)\n'; cat "$T/guard.real"; } > "$G"
check "a snapshot guard that lets a Project write through: install stopped at the post-check (exit 3)" stops "$T/pc.log" "$SRC/install.sh" --apply "$PG"
check "a snapshot guard that lets a Project write through: the post-check names it" grep -q "post-check: smoke check failed on the installed snapshot" "$T/pc.log"
cp -p "$T/guard.real" "$G"
uninst --apply "$PG" > "$T/upg.log" 2>&1 || { cat "$T/upg.log"; bad "pguard uninstall exit"; }
check "a snapshot guard that lets a Project write through, then uninstall: directory and registry as before" test "$before" = "$(state "$PG")"
ln -s "$SRC" "$T/srclink"
set +e; "$T/srclink/install.sh" --apply "$T/srclink" > "$T/refuse.log" 2>&1; rc=$?; set -e
check "refuses the source dir when run through a symlink to it" test "$rc" = 1 -a -n "$(grep 'gh-board source itself' "$T/refuse.log")"
set +e; "$SRC/install.sh" > "$T/usage.log" 2>&1; rc=$?; python3 -I "$SRC/lib/ghboard_install.py" frobnicate "$P2" >> "$T/usage.log" 2>&1; rc2=$?; set -e
check "usage: no directory or a bad command exits 2 with usage" test "$rc $rc2" = "2 2" -a -n "$(grep usage: "$T/usage.log")"
mkdir -p "$T/noclaude"; ln -s "$(command -v git)" "$T/noclaude/git"
set +e; PATH="$T/noclaude" "$(command -v python3)" -I "$SRC/lib/ghboard_install.py" status "$P2" > "$T/noclaude.log" 2>&1; rc=$?; set -e
check "claude missing: clean message, exit 1" test "$rc" = 1 -a -n "$(grep 'claude. not found on PATH' "$T/noclaude.log")"

echo "== a failed step stops the run (no rollback); uninstall then removes what it did"
P4="$T/p4"; mkdir -p "$P4"; git -C "$P4" init -q
before="$(state "$P4")"
fake_fail plugin install
check "failed step: exit 3, says a rerun finishes it" stops "$T/rb.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P4"
check "failed step: names the step that failed" grep -qF 'FAILED: `claude plugin install' "$T/rb.log"
check "failed step: no rollback claimed" lacks "$T/rb.log" "rolled back"
check "failed step: the manifest says the install is pending" test "$(mf "$P4" pending)" = install
check "failed step: status reports the unfinished run (exit 4)" test "$(status_rc "$P4")" = 4 -a -n "$(grep 'did not finish' "$T/status.log")"
uninst --apply "$P4" > "$T/rbu.log" 2>&1 || { cat "$T/rbu.log"; bad "p4 uninstall after the failed install"; }
check "failed step, then uninstall: directory and registry as before" test "$before" = "$(state "$P4")"

echo "== a step does its work, then fails: a rerun finishes the run"
fake_fail after plugin marketplace add
check "partial step: exit 3" stops "$T/rba.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P4"
inst --apply "$P4" > "$T/rba2.log" 2>&1 || { cat "$T/rba2.log"; bad "partial step: rerun exit"; }
check "partial step, rerun: says it finishes the earlier run" grep -q "did not finish in .*: finishing it" "$T/rba2.log"
check "partial step, rerun: healthy, no longer pending" test "$(status_rc "$P4")" = 0 -a -z "$(grep pending "$P4/.claude/gh-board/manifest.json")"
uninst --apply "$P4" > /dev/null || bad "p4 uninstall exit"
check "partial step, rerun, uninstall: directory and registry as before" test "$before" = "$(state "$P4")"

echo "== the snapshot fails validation half way: no partial copy is left"
fake_fail plugin validate "$P4/.claude/gh-board/dist"
check "snapshot failure: exit 3" stops "$T/rbv.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P4"
check "snapshot failure: no .partial copy, no snapshot under the real name" test -z "$(find "$P4/.claude/gh-board/dist" -mindepth 1)"
uninst --apply "$P4" > /dev/null || bad "p4 uninstall exit"
check "snapshot failure, then uninstall: directory and registry as before" test "$before" = "$(state "$P4")"

echo "== two directories: removing one leaves the other working"
P5="$T/p5"; P6="$T/p6"; mkdir -p "$P5" "$P6"; git -C "$P5" init -q; git -C "$P6" init -q
inst --apply "$P5" > "$T/i5.log" || { cat "$T/i5.log"; bad "p5 install exit"; }
inst --apply "$P6" > "$T/i6.log" || { cat "$T/i6.log"; bad "p6 install exit"; }
check "p5 and p6 have different marketplaces" test "$(mf "$P5" marketplace)" != "$(mf "$P6" marketplace)"
uninst --apply "$P5" > "$T/u5.log"
check "p6: still enabled after p5 uninstall" grep -q "\"$(mf "$P6" pluginId)\": true" "$P6/.claude/settings.local.json"
ip="$(loaded "$P6")"
check "p6: claude plugin list shows it" test -n "$ip"
check "p6: loads from its own snapshot" test "$ip" = "$P6/.claude/gh-board/dist/$(mf "$P6" version)/plugin"
check "p6: snapshot guard still present" test -f "$ip/scripts/guard.py"


echo "== upgrade: a code change reaches an installed directory only via --upgrade"
setver 9.9.9
chmod u+w "$SRC/plugin/scripts/guard.py"; echo "# e2e-marker" >> "$SRC/plugin/scripts/guard.py"
check "before upgrade: loaded copy unchanged" lacks "$ip/scripts/guard.py" "e2e-marker"
inst --upgrade --apply "$P6" > "$T/up6.log" || { cat "$T/up6.log"; bad "p6 upgrade exit"; }
ip2="$(loaded "$P6")"
check "after upgrade: says to run /reload-plugins" grep -q "^upgraded gh-board in .* to 9\.9\.9\. Run /reload-plugins in open Claude Code sessions in this directory (or start a new session) to load it\.$" "$T/up6.log"
check "after upgrade: loads the 9.9.9 snapshot" test "$ip2" = "$P6/.claude/gh-board/dist/9.9.9/plugin"
check "after upgrade: loaded copy has the change" grep -q e2e-marker "$ip2/scripts/guard.py"
check "after upgrade: the snapshot's gh-board says 9.9.9" test "$("$ip2/bin/gh-board" --version)" = 9.9.9
check "after upgrade: manifest version 9.9.9" grep -q '"version": "9.9.9"' "$P6/.claude/gh-board/manifest.json"
check "after upgrade: previous snapshot kept for running sessions" test -d "$ip"
echo "== upgrade stops at a failed step; a rerun finishes it"
setver 9.9.10
fake_fail once plugin update
check "upgrade stopped: exit 3" stops "$T/uprb.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --upgrade --apply "$P6"
check "upgrade stopped: the manifest says the upgrade is pending" test "$(mf "$P6" pending)" = "upgrade to 9.9.10"
check "upgrade stopped: status exit 4, says it did not finish" test "$(status_rc "$P6")" = 4 -a -n "$(grep 'upgrade to 9.9.10) did not finish' "$T/status.log")"
PATH="$T/fakebin:$PATH" "$SRC/install.sh" --upgrade --apply "$P6" > "$T/uprb2.log" 2>&1 || { cat "$T/uprb2.log"; bad "upgrade rerun exit"; }
check "upgrade rerun: healthy, loads 9.9.10" test "$(status_rc "$P6")" = 0 -a "$(loaded "$P6")" = "$P6/.claude/gh-board/dist/9.9.10/plugin"
check "upgrade rerun: 9.9.9 kept as the previous snapshot" test -d "$P6/.claude/gh-board/dist/9.9.9/plugin"
check "upgrade rerun: the snapshot older than the previous one removed" test ! -e "$ip"

echo "== uninstall stops on failure and a rerun finishes it"
fake_fail plugin marketplace remove
PATH="$T/fakebin:$PATH" "$SRC/uninstall.sh" --apply "$P6" > "$T/ufail.log" 2>&1 && bad "uninstall: should stop" || true
check "uninstall failure: says safe to rerun" grep -q "safe to rerun" "$T/ufail.log"
check "uninstall failure: no false rollback claim" lacks "$T/ufail.log" "nothing from this run is left"
check "uninstall failure: exit 3" test "$(set +e; PATH="$T/fakebin:$PATH" "$SRC/uninstall.sh" --apply "$P6" >/dev/null 2>&1; echo $?)" = 3
uninst --apply "$P6" > "$T/u6.log" || { cat "$T/u6.log"; bad "uninstall rerun exit"; }
check "p6: removed cleanly" test ! -e "$P6/.claude/gh-board/manifest.json"
check "p6: no exclude lines left (nothing kept)" lacks "$P6/.git/info/exclude" "added by gh-board"
check "p6: plugin gone from list" list_lacks_dir "$P6"
check "p6: directory empty again (only .git)" test "$(ls -A "$P6")" = ".git"

echo "== a failed install in one directory leaves another working"
P8="$T/p8"; P9="$T/p9"; mkdir -p "$P8" "$P9"; git -C "$P8" init -q; git -C "$P9" init -q
inst --apply "$P8" > "$T/i8.log" || { cat "$T/i8.log"; bad "p8 install exit"; }
fake_fail plugin install
check "p9: stopped (exit 3)" stops "$T/rb9.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P9"
check "p8: still loads its snapshot after p9's failed install" test "$(loaded "$P8")" = "$P8/.claude/gh-board/dist/9.9.10/plugin"
check "p8: marketplace still registered" reg_has "$(mf "$P8" marketplace)"
check "p8: status healthy" test "$(status_rc "$P8")" = 0
uninst --apply "$P9" > "$T/u9.log" || { cat "$T/u9.log"; bad "p9 uninstall exit"; }
check "p8: still healthy after p9's uninstall" test "$(status_rc "$P8")" = 0
uninst --apply "$P8" > "$T/u8.log"

echo "== per-directory snapshots: what a session loads"
P12="$T/p12"; P13="$T/p13"; mkdir -p "$P12" "$P13"; git -C "$P12" init -q; git -C "$P13" init -q
inst --apply "$P12" > "$T/i12.log" || { cat "$T/i12.log"; bad "p12 install exit"; }
D12="$P12/.claude/gh-board/dist/9.9.10"
check "p12: snapshot is read-only" test -z "$(writable_in "$D12")"
check "p12: plugin list loads the snapshot" test "$(loaded "$P12")" = "$D12/plugin"
check "p12: a real session reads the snapshot's hooks.json" test "$(session_hooks "$P12")" = "$D12/plugin/hooks/hooks.json"
check "p12: status healthy (exit 0)" test "$(status_rc "$P12")" = 0
echo "-- the source changes, same version"
cp "$SRC/plugin/scripts/guard.py" "$T/guard.saved"
echo "# src-edit" >> "$SRC/plugin/scripts/guard.py"
python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["description"]="edited"; open(p,"w").write(json.dumps(d))' "$SRC/.claude-plugin/marketplace.json"
check "source edit does not reach the snapshot" lacks "$D12/plugin/scripts/guard.py" "src-edit"
check "source edit: session still reads the snapshot" test "$(session_hooks "$P12")" = "$D12/plugin/hooks/hooks.json"
check "source edit: status still healthy" test "$(status_rc "$P12")" = 0
check "source edit: status says the source differs under the same version" grep -q "differs from the installed 9.9.10 under the same version" "$T/status.log"
before="$(state "$P12")"
inst --upgrade --apply "$P12" > "$T/sv.log" 2>&1 && bad "same version, changed source: upgrade should refuse" || true
check "same version, changed source: upgrade refused" grep -q "A version's code never changes" "$T/sv.log"
check "same version, changed source: nothing changed" test "$before" = "$(state "$P12")"
echo "-- two directories on different versions"
setver 9.9.20
inst --apply "$P13" > "$T/i13.log" || { cat "$T/i13.log"; bad "p13 install exit"; }
D13="$P13/.claude/gh-board/dist/9.9.20"
check "p13: loads its own 9.9.20 snapshot" test "$(session_hooks "$P13")" = "$D13/plugin/hooks/hooks.json"
check "p13: snapshot has the source edit" grep -q src-edit "$D13/plugin/scripts/guard.py"
check "p12: still loads 9.9.10" test "$(session_hooks "$P12")" = "$D12/plugin/hooks/hooks.json"
echo "-- upgrading one directory leaves the other alone"
inst --upgrade --apply "$P12" > "$T/up12.log" || { cat "$T/up12.log"; bad "p12 upgrade exit"; }
check "p12: now loads 9.9.20" test "$(session_hooks "$P12")" = "$P12/.claude/gh-board/dist/9.9.20/plugin/hooks/hooks.json"
check "p13: unaffected by p12 upgrade" test "$(loaded "$P13")" = "$D13/plugin"
check "p13: status healthy" test "$(status_rc "$P13")" = 0
setver 9.9.21
inst --upgrade --apply "$P12" > "$T/up12b.log" || { cat "$T/up12b.log"; bad "p12 second upgrade exit"; }
check "p12: loads 9.9.21" test "$(loaded "$P12")" = "$P12/.claude/gh-board/dist/9.9.21/plugin"
check "p12: previous snapshot 9.9.20 kept" test -d "$P12/.claude/gh-board/dist/9.9.20"
check "p12: older snapshot 9.9.10 pruned" test ! -e "$D12"
inst --upgrade --apply "$P12" > "$T/up12c.log" || { cat "$T/up12c.log"; bad "p12 same-version re-upgrade exit"; }
check "same-version re-upgrade: says unchanged" grep -q "plugin already at 9.9.21 with the same code" "$T/up12c.log"
check "same-version re-upgrade: previous snapshot 9.9.20 still kept" test -d "$P12/.claude/gh-board/dist/9.9.20"
echo "-- damaged snapshot"
chmod u+w "$D13/plugin/scripts/guard.py" "$D13/plugin/scripts"; echo "# tampered" >> "$D13/plugin/scripts/guard.py"
check "damaged: status exit 4" test "$(status_rc "$P13")" = 4
check "damaged: status names the problem" grep -q "PROBLEM: the plugin snapshot .* changed since install" "$T/status.log"
check "damaged: status at another source version suggests --upgrade" grep -q "PROBLEM: .* Fix: install.sh --upgrade --apply" "$T/status.log"
inst --upgrade "$P13" > "$T/dmg-up.log"
check "damaged: an upgrade would fix it (dry run)" grep -q "problem, fixed by this run: the plugin snapshot" "$T/dmg-up.log"
inst --repair --apply "$P13" > "$T/dmg-r1.log" 2>&1 && bad "damaged: repair from a 9.9.21 source should refuse" || true
check "damaged: repair refused when the source is at another version" grep -q "Repair restores 9.9.20 exactly" "$T/dmg-r1.log"
setver 9.9.20; echo "# other change" >> "$SRC/plugin/scripts/guard.py"
inst --repair --apply "$P13" > "$T/dmg-r2.log" 2>&1 && bad "damaged: repair from a changed source should refuse" || true
check "damaged: repair refused when the source code differs" grep -q "repair cannot restore it" "$T/dmg-r2.log"
cp "$T/guard.saved" "$SRC/plugin/scripts/guard.py"; echo "# src-edit" >> "$SRC/plugin/scripts/guard.py"
before="$(state "$P13")"
inst --repair "$P13" > "$T/dmg-dry.log"
check "repair dry run writes nothing" test "$before" = "$(state "$P13")"
inst --repair --apply "$P13" > "$T/dmg-r3.log" || { cat "$T/dmg-r3.log"; bad "damaged: repair exit"; }
check "repair dry run listed every step the repair did" same_steps "$T/dmg-dry.log" "$T/dmg-r3.log"
check "damaged: repaired, status healthy" test "$(status_rc "$P13")" = 0
check "damaged: tamper gone" lacks "$D13/plugin/scripts/guard.py" "tampered"
check "damaged: snapshot read-only again" test -z "$(writable_in "$D13")"
check "damaged: no broken copy left" test "$(ls "$P13/.claude/gh-board/dist")" = 9.9.20
echo "-- tampered marketplace.json in the snapshot"
MK13="$D13/.claude-plugin/marketplace.json"
chmod u+w "$MK13"; python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d["owner"]["name"]="tampered"; open(p,"w").write(json.dumps(d))' "$MK13"; chmod u-w "$MK13"
check "tampered marketplace.json: status exit 4" test "$(status_rc "$P13")" = 4
check "tampered marketplace.json: status names the snapshot" grep -q "PROBLEM: the plugin snapshot .* changed since install" "$T/status.log"
inst --repair --apply "$P13" > "$T/mk.log" || { cat "$T/mk.log"; bad "tampered marketplace.json: repair exit"; }
check "tampered marketplace.json: repaired, status healthy" test "$(status_rc "$P13")" = 0
check "tampered marketplace.json: tamper gone" lacks "$MK13" "tampered"
echo "-- a symlink added inside the snapshot"
chmod u+w "$D13/plugin"; ln -s /etc "$D13/plugin/extra"; chmod u-w "$D13/plugin"
check "symlink in snapshot: status exit 4" test "$(status_rc "$P13")" = 4
inst --repair --apply "$P13" > "$T/sl.log" || { cat "$T/sl.log"; bad "symlink in snapshot: repair exit"; }
check "symlink in snapshot: repaired, status healthy" test "$(status_rc "$P13")" = 0
check "symlink in snapshot: link gone" test ! -L "$D13/plugin/extra"
echo "-- missing snapshot"
chmod -R u+w "$D13"; rm -rf "$D13"
check "missing: status exit 4" test "$(status_rc "$P13")" = 4
inst --repair --apply "$P13" > "$T/miss.log" || { cat "$T/miss.log"; bad "missing: repair exit"; }
check "missing: repaired, status healthy" test "$(status_rc "$P13")" = 0
check "missing: session reads the snapshot again" test "$(session_hooks "$P13")" = "$D13/plugin/hooks/hooks.json"
echo "-- plugin disabled in this directory"
(cd "$P13" && claude plugin disable "$(mf "$P13" pluginId)" --scope local) > /dev/null 2>&1
check "disabled: status exit 4" test "$(status_rc "$P13")" = 4
inst --repair --apply "$P13" > "$T/dis.log" || { cat "$T/dis.log"; bad "disabled: repair exit"; }
check "disabled: repaired, status healthy" test "$(status_rc "$P13")" = 0
echo "-- moved project"
P13M="$T/p13moved"; mv "$P13" "$P13M"
check "moved: status exit 4" test "$(status_rc "$P13M")" = 4
check "moved: status says moved or copied" grep -q "moved or copied from $P13" "$T/status.log"
M13OLD="$(mf "$P13M" marketplace)"
session_hooks "$P13M" > /dev/null || true
check "moved: a session there before the repair left a record of the old plugin id" has_rec "gh-board@$M13OLD" "$P13M"
inst --repair --apply "$P13M" > "$T/mv.log" || { cat "$T/mv.log"; bad "moved: repair exit"; }
check "moved: repaired, status healthy" test "$(status_rc "$P13M")" = 0
check "moved: gets a marketplace named for its new place" test "$(mf "$P13M" marketplace)" = "$(mname "$P13M")"
check "moved: the old folder's dead registration removed" reg_lacks "$M13OLD"
check "moved: the record of the old plugin id removed" lacks_rec "gh-board@$M13OLD" "$P13M"
check "moved: session reads the snapshot at the new place" test "$(session_hooks "$P13M")" = "$P13M/.claude/gh-board/dist/9.9.20/plugin/hooks/hooks.json"
echo "-- copied project (original still there)"
P13C="$T/p13copy"; cp -a "$P13M" "$P13C"
mkdir -p "$P13C/build"; session_hooks "$P13C/build" > /dev/null || true; rm -rf "$P13C/build"   # a record whose folder is gone
P13ID="$(mf "$P13M" pluginId)"
check "copy: status exit 4" test "$(status_rc "$P13C")" = 4
check "copy: before repair, a session there loads the ORIGINAL's snapshot" test "$(session_hooks "$P13C")" = "$P13M/.claude/gh-board/dist/9.9.20/plugin/hooks/hooks.json"
check "copy: that session left a record for the copy" has_rec "$P13ID" "$P13C"
fake_fail after plugin install "gh-board@$(mname "$P13C")"
check "copy repair stopped: exit 3" stops "$T/cprb.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --repair --apply "$P13C"
check "copy repair stopped: the manifest says the repair is pending" test "$(mf "$P13C" pending)" = repair
inst --repair --apply "$P13C" > "$T/cp.log" || { cat "$T/cp.log"; bad "copy: repair exit"; }
check "copy: gets its own marketplace" test "$(mf "$P13C" marketplace)" != "$(mf "$P13M" marketplace)"
check "copy: its record of the original's plugin removed" lacks_rec "$P13ID" "$P13C"
check "copy: exclude file recorded is the copy's own" test "$(mf "$P13C" exclude | grep -o "$P13C/.git/info/exclude")" = "$P13C/.git/info/exclude"
check "copy: status healthy" test "$(status_rc "$P13C")" = 0
check "copy: loads its own snapshot" test "$(loaded "$P13C")" = "$P13C/.claude/gh-board/dist/9.9.20/plugin"
check "original: still healthy after the copy's repair" test "$(status_rc "$P13M")" = 0
check "original: still loads its own snapshot" test "$(loaded "$P13M")" = "$P13M/.claude/gh-board/dist/9.9.20/plugin"
uninst --apply "$P13C" > "$T/ucp.log" || { cat "$T/ucp.log"; bad "copy: uninstall exit"; }
check "original: healthy after the copy's uninstall" test "$(status_rc "$P13M")" = 0
echo "-- copied project, its repair stopped before it left the original's records: uninstall removes the copy's own"
P13D="$T/p13copy2"; cp -a "$P13M" "$P13D"
session_hooks "$P13D" > /dev/null || true
check "copy 2: a session there left a record for the copy" has_rec "$P13ID" "$P13D"
fake_fail plugin uninstall "$P13ID"
check "copy 2 repair stopped: exit 3" stops "$T/cp2.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --repair --apply "$P13D"
uninst --apply "$P13D" > "$T/ucp2.log" || { cat "$T/ucp2.log"; bad "copy 2: uninstall exit"; }
check "copy 2, stopped repair, then uninstall: the copy's records removed" no_recs_at "$P13D"
check "copy 2, stopped repair, then uninstall: copy empty again (only .git)" test "$(ls -A "$P13D")" = ".git"
check "copy 2: the original still healthy" test "$(status_rc "$P13M")" = 0
echo "-- copied project, never repaired: its uninstall leaves the original alone"
P13U="$T/p13unrepaired"; cp -a "$P13M" "$P13U"
ex13="$(sha256sum < "$P13M/.git/info/exclude")"
session_hooks "$P13U" > /dev/null || true
check "unrepaired copy: a session there left a record for the copy" has_rec "$P13ID" "$P13U"
mkdir -p "$P13U/sub"; session_hooks "$P13U/sub" > /dev/null || true
uninst --apply "$P13U" > "$T/ucu.log" || { cat "$T/ucu.log"; bad "unrepaired copy: uninstall exit"; }
check "unrepaired copy uninstall: says the marketplace stays registered" grep -q "left registered" "$T/ucu.log"
check "unrepaired copy uninstall: original's exclude file untouched" test "$ex13" = "$(sha256sum < "$P13M/.git/info/exclude")"
check "unrepaired copy uninstall: original's git status clean" test -z "$(git -C "$P13M" status --porcelain)"
check "unrepaired copy uninstall: original healthy" test "$(status_rc "$P13M")" = 0
check "unrepaired copy uninstall: copy's records removed (subdirectory too)" no_recs_at "$P13U"
check "unrepaired copy uninstall: copy's subdirectory record removed" no_recs_at "$P13U/sub"
check "unrepaired copy uninstall: copy's own exclude lines removed" lacks "$P13U/.git/info/exclude" "added by gh-board"
rmdir "$P13U/sub"
check "unrepaired copy uninstall: copy empty again (only .git)" test "$(ls -A "$P13U")" = ".git"
echo "-- moved project, never repaired: uninstall still removes its marketplace"
P16="$T/p16"; mkdir -p "$P16"; git -C "$P16" init -q
inst --apply "$P16" > "$T/i16.log" || { cat "$T/i16.log"; bad "p16 install exit"; }
M16="$(mf "$P16" marketplace)"; P16M="$T/p16moved"; mv "$P16" "$P16M"
uninst --apply "$P16M" > "$T/u16.log" || { cat "$T/u16.log"; bad "unrepaired move: uninstall exit"; }
check "unrepaired move: marketplace removed" reg_lacks "$M16"
check "unrepaired move: no records left" no_recs_at "$P16"
check "unrepaired move: no exclude lines left" lacks "$P16M/.git/info/exclude" "added by gh-board"
check "unrepaired move: empty again (only .git)" test "$(ls -A "$P16M")" = ".git"
echo "-- marketplace name taken over by another folder (everything else intact)"
P13X="$T/p13hijack"; cp -a "$P13M" "$P13X"
(cd "$P13X" && claude plugin marketplace add "$P13X/.claude/gh-board/dist/9.9.20" --scope local) > /dev/null 2>&1
check "hijacked: status exit 4" test "$(status_rc "$P13M")" = 4
check "hijacked: status says it points elsewhere" grep -q "points at $P13X" "$T/status.log"
fake_fail after plugin marketplace add "$P13M"
check "hijack repair stopped: exit 3" stops "$T/hjrb.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --repair --apply "$P13M"
inst --repair --apply "$P13M" > "$T/hj.log" || { cat "$T/hj.log"; bad "hijacked: repair exit"; }
check "hijacked: repaired, loads its own snapshot again" test "$(loaded "$P13M")" = "$P13M/.claude/gh-board/dist/9.9.20/plugin"
check "hijacked: status healthy" test "$(status_rc "$P13M")" = 0
chmod -R u+w "$P13X"; rm -rf "$P13X"
echo "-- the gh-board lines removed from the git exclude file"
cp "$P13M/.git/info/exclude" "$T/ex13.saved"; grep -v "gh-board" "$T/ex13.saved" > "$P13M/.git/info/exclude"
check "not ignored: status exit 4" test "$(status_rc "$P13M")" = 4
check "not ignored: status names the problem" grep -q "PROBLEM: .claude/gh-board/ is not ignored by git" "$T/status.log"
inst --repair --apply "$P13M" > "$T/ex.log" || { cat "$T/ex.log"; bad "not ignored: repair exit"; }
check "not ignored: repaired, status healthy" test "$(status_rc "$P13M")" = 0
check "not ignored: gh-board's own paths hidden again" test -z "$(git -C "$P13M" status --porcelain -uall)"
cp "$T/ex13.saved" "$P13M/.git/info/exclude"
echo "-- repair stops half way, after moving the tampered snapshot aside; a rerun finishes it"
D13M="$P13M/.claude/gh-board/dist/9.9.20"
chmod u+w "$D13M/plugin/scripts/guard.py"; echo "# tampered" >> "$D13M/plugin/scripts/guard.py"
fake_fail plugin validate "$D13M"
check "repair stopped: exit 3" stops "$T/rprb.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --repair --apply "$P13M"
check "repair stopped: the tampered snapshot moved aside, not deleted" test -n "$(ls -d "$D13M".broken-* 2>/dev/null)"
inst --repair --apply "$P13M" > "$T/rp2.log" || { cat "$T/rp2.log"; bad "repair rerun exit"; }
check "repair rerun: healthy" test "$(status_rc "$P13M")" = 0
check "repair rerun: the snapshot moved aside is removed" test -z "$(ls -d "$D13M".broken-* 2>/dev/null)"
echo "-- upgrade dry run writes nothing; going back to the kept previous version reuses its snapshot"
before="$(state "$P12")"
inst --upgrade "$P12" > "$T/updry.log"
check "upgrade dry run writes nothing" test "$before" = "$(state "$P12")"
inst --upgrade --apply "$P12" > "$T/upback.log" || { cat "$T/upback.log"; bad "p12 back to 9.9.20 exit"; }
check "back to 9.9.20: kept snapshot reused" grep -q "kept snapshot .* matches this source: reused" "$T/upback.log"
check "back to 9.9.20: loads it" test "$(loaded "$P12")" = "$P12/.claude/gh-board/dist/9.9.20/plugin"
check "back to 9.9.20: status healthy" test "$(status_rc "$P12")" = 0
echo "-- a stray file and a symlink in dist/: removed, the link's target untouched"
mkdir -p "$T/outside"; echo keep > "$T/outside/f"; chmod 555 "$T/outside"
echo x > "$P12/.claude/gh-board/dist/stray.txt"; ln -s "$T/outside" "$P12/.claude/gh-board/dist/link"
uninst --apply "$P12" > "$T/u12.log" || { cat "$T/u12.log"; bad "p12 uninstall exit"; }
check "stray entries: dist/ removed" test ! -e "$P12/.claude/gh-board/dist"
check "stray entries: the link's target kept, mode unchanged" test -f "$T/outside/f" -a "$(stat -c %a "$T/outside")" = 555
uninst --apply "$P13M" > "$T/u13.log" || { cat "$T/u13.log"; bad "p13 uninstall exit"; }
check "p12, p13: snapshots removed" test ! -e "$P12/.claude/gh-board/dist" -a ! -e "$P13M/.claude/gh-board/dist"

echo "== one run at a time per directory"
P22="$T/p22"; mkdir -p "$P22"; git -C "$P22" init -q
python3 -I -c 'import fcntl,os,sys,time; fd=os.open(sys.argv[1], os.O_RDONLY); fcntl.flock(fd, fcntl.LOCK_EX); open(sys.argv[2], "w").close(); time.sleep(120)' "$P22" "$T/locked" &
lockpid=$!
for _ in $(seq 100); do [ -e "$T/locked" ] && break; sleep 0.1; done
set +e; inst --apply "$P22" > "$T/lock.log" 2>&1; rc=$?; set -e
kill "$lockpid" 2>/dev/null || true; wait "$lockpid" 2>/dev/null || true
check "locked: refused with exit 1" test "$rc" = 1
check "locked: says another run is working" grep -q "another gh-board run is working on" "$T/lock.log"
check "locked: nothing written" test ! -e "$P22/.claude"

echo "== a damaged manifest: a clean message, no traceback"
inst --apply "$P22" > "$T/i22.log" || { cat "$T/i22.log"; bad "p22 install exit"; }
cp "$P22/.claude/gh-board/manifest.json" "$T/m22.saved"
echo '{broken' > "$P22/.claude/gh-board/manifest.json"
check "broken manifest: status exit 1" test "$(status_rc "$P22")" = 1
check "broken manifest: says not valid JSON" grep -q "manifest.json is not valid JSON" "$T/status.log"
check "broken manifest: no traceback" lacks "$T/status.log" "Traceback"
python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); del d["pluginHash"]; open(sys.argv[2],"w").write(json.dumps(d))' "$T/m22.saved" "$P22/.claude/gh-board/manifest.json"
set +e; uninst --apply "$P22" > "$T/u22b.log" 2>&1; rc=$?; set -e
check "manifest lacking a key: uninstall refuses with exit 1" test "$rc" = 1
check "manifest lacking a key: names the key" grep -q "lacks pluginHash" "$T/u22b.log"
cp "$T/m22.saved" "$P22/.claude/gh-board/manifest.json"
uninst --apply "$P22" > "$T/u22.log" || { cat "$T/u22.log"; bad "p22 uninstall exit"; }
check "p22: empty again (only .git)" test "$(ls -A "$P22")" = ".git"

echo "== subdirectory of a repo: refused"
P11="$T/p11"; mkdir -p "$P11/pkg"; git -C "$P11" init -q
"$SRC/install.sh" --apply "$P11/pkg" > "$T/i11.log" 2>&1 && bad "subdir: install should refuse" || true
check "subdir: refusal names the repo top" grep -q "install there instead: $P11" "$T/i11.log"
check "subdir: nothing written" test ! -e "$P11/pkg/.claude" -a ! -e "$P11/.claude"

echo "== linked git worktree: refused, nothing written (Claude Code keeps local settings in the main checkout)"
P7="$T/p7"; mkdir -p "$P7"; git -C "$P7" init -q
git -C "$P7" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
git -C "$P7" worktree add -q "$T/p7wt" -b wt
before7="$(snap "$P7"; snap "$T/p7wt")"
"$SRC/install.sh" --apply "$T/p7wt" > "$T/i7.log" 2>&1 && bad "worktree: install should refuse" || true
check "worktree: refusal names the main checkout" grep -q "install there instead: $P7" "$T/i7.log"
check "worktree: nothing written" test "$before7" = "$(snap "$P7"; snap "$T/p7wt")"
check "worktree: main checkout still installs" "$SRC/install.sh" --apply "$P7"
mkdir -p "$P7/sub/deep"
check "a session in a subdirectory loads this directory's snapshot" test "$(session_hooks "$P7/sub/deep")" = "$P7/.claude/gh-board/dist/$(mf "$P7" version)/plugin/hooks/hooks.json"
check "worktree: main checkout uninstalls" "$SRC/uninstall.sh" --apply "$P7"

echo "== git exclude file without a newline at its end"
P24="$T/p24"; mkdir -p "$P24"; git -C "$P24" init -q; printf '*.log' > "$P24/.git/info/exclude"
inst --apply "$P24" > "$T/i24.log" || { cat "$T/i24.log"; bad "p24 install exit"; }
check "no final newline: the project's last pattern still works" git -C "$P24" check-ignore -q x.log
check "no final newline: gh-board paths ignored" git -C "$P24" check-ignore -q .claude/gh-board/manifest.json
MONO2="$T/mono2"; mkdir -p "$MONO2"; git -C "$MONO2" init -q; printf '/build/\n' > "$MONO2/.git/info/exclude"
(cd "$P24" && tar --exclude=.git -cf - .) | (mkdir -p "$MONO2/sub" && cd "$MONO2/sub" && tar -xf -)
uninst --apply "$MONO2/sub" > "$T/u24c.log" || { cat "$T/u24c.log"; bad "p24 copy uninstall exit"; }
check "no final newline, copy in another repo: that repo's exclude file byte-identical" test "$(od -c < "$MONO2/.git/info/exclude")" = "$(printf '/build/\n' | od -c)"
uninst --apply "$P24" > "$T/u24.log" || { cat "$T/u24.log"; bad "p24 uninstall exit"; }
check "no final newline: exclude file byte-identical after uninstall" test "$(cat "$P24/.git/info/exclude")" = '*.log' -a "$(wc -c < "$P24/.git/info/exclude")" = 5

echo "== a moved directory's repair killed part-way, on an exclude file without a final newline"
P57="$T/p57"; mkdir -p "$P57"; git -C "$P57" init -q; printf '*.log' > "$P57/.git/info/exclude"
inst --apply "$P57" > /dev/null || bad "p57 install exit"
mv "$P57" "$T/p57m"; P57="$T/p57m"
k="$(inst --repair "$P57" | step_of 'claude plugin marketplace add')"
set +e; GH_BOARD_FAILPOINT="step:$k" inst --repair --apply "$P57" > "$T/k57.log" 2>&1; rc=$?; set -e
check "moved, repair killed: killed (exit 137)" test -n "$k" -a "$rc" = 137
inst --repair --apply "$P57" > "$T/r57.log" 2>&1 || { cat "$T/r57.log"; bad "p57 repair rerun"; }
check "moved, repair killed, rerun: healthy" test "$(status_rc "$P57")" = 0
uninst --apply "$P57" > /dev/null || bad "p57 uninstall exit"
check "moved, repair killed, rerun, uninstall: exclude file byte-identical" test "$(cat "$P57/.git/info/exclude")" = '*.log' -a "$(wc -c < "$P57/.git/info/exclude")" = 5

echo "== a moved directory's repair killed part-way, then moved again: the rerun removes the name it gave the middle place"
P58="$T/p58"; mkdir -p "$P58"; git -C "$P58" init -q
inst --apply "$P58" > /dev/null || bad "p58 install exit"
mv "$P58" "$T/p58b"; P58="$T/p58b"; m58b="$(mname "$P58")"
k="$(inst --repair "$P58" | step_of 'claude plugin install')"
set +e; GH_BOARD_FAILPOINT="step:$k" inst --repair --apply "$P58" > "$T/k58.log" 2>&1; rc=$?; set -e
check "moved twice: the repair killed after registering the middle place (exit 137)" test -n "$k" -a "$rc" = 137
check "moved twice: the middle place's marketplace registered before the kill" reg_has "$m58b"
mv "$P58" "$T/p58c"; P58="$T/p58c"
inst --repair --apply "$P58" > "$T/r58.log" 2>&1 || { cat "$T/r58.log"; bad "p58 repair rerun"; }
check "moved twice, rerun: healthy" test "$(status_rc "$P58")" = 0
check "moved twice, rerun: the middle place's marketplace removed" reg_lacks "$m58b"
uninst --apply "$P58" > /dev/null || bad "p58 uninstall exit"
check "moved twice, then uninstall: empty again (only .git)" test "$(ls -A "$P58")" = ".git"
check "moved twice, then uninstall: no records at the middle place" no_recs_at "$T/p58b"
check "moved twice, then uninstall: no records at the last place" no_recs_at "$P58"

echo "== uninstall killed between removing the manifest and its folders: a rerun removes them"
P59="$T/p59"; mkdir -p "$P59"; git -C "$P59" init -q
inst --apply "$P59" > /dev/null || bad "p59 install exit"
set +e; GH_BOARD_FAILPOINT=uninstall:manifest-removed uninst --apply "$P59" > "$T/k59.log" 2>&1; rc=$?; set -e
check "uninstall killed after removing the manifest: killed (exit 137), gh-board's folders left" test "$rc" = 137 -a -d "$P59/.claude/gh-board" -a ! -e "$P59/.claude/gh-board/manifest.json"
uninst --apply "$P59" > "$T/u59.log" 2>&1 || { cat "$T/u59.log"; bad "p59 uninstall rerun"; }
check "uninstall killed after removing the manifest: a rerun removes gh-board's empty folders" test ! -e "$P59/.claude/gh-board"

echo "== install killed in its first step, then uninstall (no manifest yet): gh-board's folders and temp file removed"
P60="$T/p60"; mkdir -p "$P60"; git -C "$P60" init -q
set +e; GH_BOARD_FAILPOINT=write:manifest.json inst --apply "$P60" > "$T/k60.log" 2>&1; rc=$?; set -e
check "killed in the first step: killed (exit 137), a temp file and no manifest" test "$rc" = 137 -a ! -e "$P60/.claude/gh-board/manifest.json" -a -n "$(find "$P60/.claude" -name '*.gh-board-tmp')"
uninst --apply "$P60" > "$T/u60.log" 2>&1 || { cat "$T/u60.log"; bad "p60 uninstall exit"; }
check "killed in the first step, then uninstall: the temp file and gh-board's folders removed" test -z "$(find "$P60/.claude" -name '*.gh-board-tmp')" -a ! -e "$P60/.claude/gh-board"

echo "== a moved directory without its own settings file: repair killed early, then uninstall"
P61="$T/p61"; mkdir -p "$P61"; git -C "$P61" init -q; ex61="$(sha256sum < "$P61/.git/info/exclude")"
inst --apply "$P61" > /dev/null || bad "p61 install exit"
mv "$P61" "$T/p61m"; P61="$T/p61m"
k="$(inst --repair "$P61" | step_of 'drop gh-board-')"
set +e; GH_BOARD_FAILPOINT="step:$k" inst --repair --apply "$P61" > "$T/k61.log" 2>&1; rc=$?; set -e
check "moved, repair killed before leaving the old name: killed (exit 137)" test -n "$k" -a "$rc" = 137
uninst --apply "$P61" > "$T/u61.log" 2>&1 || { cat "$T/u61.log"; bad "p61 uninstall exit"; }
check "moved, repair killed, then uninstall: the exclude file as before install" test "$ex61" = "$(sha256sum < "$P61/.git/info/exclude")"
check "moved, repair killed, then uninstall: empty again (only .git)" test "$(ls -A "$P61")" = ".git"

echo "== the exclude file holds a line that is not UTF-8"
P62="$T/p62"; mkdir -p "$P62"; git -C "$P62" init -q
inst --apply "$P62" > /dev/null || bad "p62 install exit"
printf 'caf\xe9.txt\n' >> "$P62/.git/info/exclude"
uninst --apply "$P62" > "$T/u62.log" 2>&1 || { cat "$T/u62.log"; bad "p62 uninstall exit"; }
check "a line that is not UTF-8: uninstall completes, the line kept byte for byte" grep -qa "$(printf 'caf\xe9.txt')" "$P62/.git/info/exclude"
check "a line that is not UTF-8: no gh-board line left" lacks "$P62/.git/info/exclude" "added by gh-board"

echo "== a process a claude call starts and leaves running does not hold gh-board's locks"
cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
case "\$*" in "plugin install"*) setsid sleep 60 < /dev/null > /dev/null 2>&1 & echo \$! > "$T/daemon.pid" ;; esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"
P63="$T/p63"; mkdir -p "$P63"; git -C "$P63" init -q
PATH="$T/fakebin:$PATH" inst --apply "$P63" > "$T/i63.log" 2>&1 || { cat "$T/i63.log"; bad "p63 install exit"; }
set +e; uninst --apply "$P63" > "$T/u63.log" 2>&1; rc=$?; set -e
kill "$(cat "$T/daemon.pid")" 2>/dev/null || true
check "a daemon a claude call started: the next run is not locked out" test "$rc" = 0 -a "$(ls -A "$P63")" = ".git"

echo "== a copy of an install in a linked worktree: its uninstall leaves the main checkout's exclude lines"
P64="$T/p64"; mkdir -p "$P64"; git -C "$P64" init -q; git -C "$P64" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
inst --apply "$P64" > /dev/null || bad "p64 install exit"
git -C "$P64" worktree add -q "$T/p64wt" -b wt64; cp -a "$P64/.claude" "$T/p64wt/.claude"
ex64="$(sha256sum < "$P64/.git/info/exclude")"
uninst --apply "$T/p64wt" > "$T/u64.log" 2>&1 || { cat "$T/u64.log"; bad "p64 worktree copy uninstall exit"; }
check "worktree copy uninstall: the main checkout's exclude file untouched" test "$ex64" = "$(sha256sum < "$P64/.git/info/exclude")"
check "worktree copy uninstall: the main checkout still healthy" test "$(status_rc "$P64")" = 0
uninst --apply "$P64" > /dev/null || bad "p64 uninstall exit"

echo "== a settings.local.json with non-ASCII text, under a Latin-1 locale"
LOC="$T/locale"; mkdir -p "$LOC"
if localedef -i en_US -f ISO-8859-1 "$LOC/en_US.ISO-8859-1" > /dev/null 2>&1; then
  P65="$T/p65"; mkdir -p "$P65/.claude"; git -C "$P65" init -q
  printf '{"env": {"NOTE": "caf\xc3\xa9 \xe0\xb8\x81"}}\n' > "$P65/.claude/settings.local.json"; cp "$P65/.claude/settings.local.json" "$T/sl65"
  LOCPATH="$LOC" LC_ALL=en_US.ISO-8859-1 "$SRC/install.sh" --apply "$P65" > "$T/i65.log" 2>&1 || { cat "$T/i65.log"; bad "p65 install exit"; }
  LOCPATH="$LOC" LC_ALL=en_US.ISO-8859-1 "$SRC/uninstall.sh" --apply "$P65" > "$T/u65.log" 2>&1 || { cat "$T/u65.log"; bad "p65 uninstall exit"; }
  check "Latin-1 locale: settings.local.json byte-identical after install and uninstall" cmp -s "$P65/.claude/settings.local.json" "$T/sl65"
else
  bad "Latin-1 locale check SKIPPED: localedef could not build en_US.ISO-8859-1"
fi

echo "== no manifest, a symlinked .claude: uninstall refuses, the other directory untouched"
O66="$T/p66o"; Q66="$T/p66q"; mkdir -p "$O66/.claude/gh-board/dist" "$Q66"; git -C "$Q66" init -q; ln -s "$O66/.claude" "$Q66/.claude"
set +e; uninst --apply "$Q66" > "$T/u66.log" 2>&1; rc=$?; set -e
check "no manifest, symlinked .claude: uninstall refused (exit 1)" test "$rc" = 1 -a -n "$(grep 'is a symlink' "$T/u66.log")"
check "no manifest, symlinked .claude: the other directory's folders untouched" test -d "$O66/.claude/gh-board/dist"

echo "== the main checkout's uninstall leaves the exclude lines a worktree copy relies on"
P67="$T/p67"; mkdir -p "$P67"; git -C "$P67" init -q; git -C "$P67" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
cp "$P67/.git/info/exclude" "$T/ex67"
inst --apply "$P67" > /dev/null || bad "p67 install exit"
git -C "$P67" worktree add -q "$T/p67wt" -b wt67; cp -a "$P67/.claude" "$T/p67wt/.claude"
uninst --apply "$P67" > "$T/u67.log" 2>&1 || { cat "$T/u67.log"; bad "p67 main checkout uninstall exit"; }
check "main checkout uninstall: the worktree copy's gh-board files still ignored" test -z "$(git -C "$T/p67wt" status --porcelain)"
uninst --apply "$T/p67wt" > /dev/null || bad "p67 worktree copy uninstall exit"
check "main checkout, then worktree copy uninstalled: exclude file as before" cmp -s "$P67/.git/info/exclude" "$T/ex67"

echo "== a .git/info/exclude kept as a symlink stays one"
P68="$T/p68"; mkdir -p "$P68" "$T/dot68"; git -C "$P68" init -q
printf '*.log\nbuild/' > "$T/dot68/exclude"; cp "$T/dot68/exclude" "$T/ex68"
rm -f "$P68/.git/info/exclude"; ln -s "$T/dot68/exclude" "$P68/.git/info/exclude"
inst --apply "$P68" > /dev/null || bad "p68 install exit"
check "symlinked exclude: still a symlink after install" test -L "$P68/.git/info/exclude"
check "symlinked exclude: gh-board's lines written through to the file it points to" grep -qxF "/.claude/gh-board/" "$T/dot68/exclude"
uninst --apply "$P68" > /dev/null || bad "p68 uninstall exit"
check "symlinked exclude: still a symlink after uninstall, its file as before" test -L "$P68/.git/info/exclude" -a "$(sha256sum < "$T/dot68/exclude")" = "$(sha256sum < "$T/ex68")"

echo "== two repositories whose .git/info/exclude links to one shared file: each uninstall keeps the other's lines"
mkdir -p "$T/dot69"; printf '*.log\n' > "$T/dot69/exclude"; cp "$T/dot69/exclude" "$T/ex69"
for r in p69a p69b; do mkdir -p "$T/$r"; git -C "$T/$r" init -q; rm -f "$T/$r/.git/info/exclude"; ln -s "$T/dot69/exclude" "$T/$r/.git/info/exclude"; done
inst --apply "$T/p69a" > /dev/null || bad "p69a install exit"
inst --apply "$T/p69b" > /dev/null || bad "p69b install exit"
uninst --apply "$T/p69b" > /dev/null || bad "p69b uninstall exit"
check "shared linked exclude file: after the second repo's uninstall, the first still healthy" test "$(status_rc "$T/p69a")" = 0
uninst --apply "$T/p69a" > /dev/null || bad "p69a uninstall exit"
check "shared linked exclude file: after both uninstalls, the shared file as before" cmp -s "$T/dot69/exclude" "$T/ex69"

echo "== a worktree whose .claude links to the main checkout's: the main checkout's uninstall removes all its lines"
P70="$T/p70"; mkdir -p "$P70"; git -C "$P70" init -q; git -C "$P70" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
cp "$P70/.git/info/exclude" "$T/ex70"
inst --apply "$P70" > /dev/null || bad "p70 install exit"
git -C "$P70" worktree add -q "$T/p70wt" -b wt70; ln -s "$P70/.claude" "$T/p70wt/.claude"
uninst --apply "$P70" > /dev/null || bad "p70 uninstall exit"
check "worktree with a linked .claude: main checkout uninstall leaves the exclude file as before" cmp -s "$P70/.git/info/exclude" "$T/ex70"

echo "== lines an uninstall keeps for files left behind survive another install's uninstall of the same exclude file"
P71="$T/p71"; mkdir -p "$P71"; git -C "$P71" init -q; git -C "$P71" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base

inst --apply "$P71" > /dev/null || bad "p71 install exit"
git -C "$P71" worktree add -q "$T/p71wt" -b wt71; cp -a "$P71/.claude" "$T/p71wt/.claude"
mkdir -p "$T/p71wt/.claude/gh-board/notes/t"; echo x > "$T/p71wt/.claude/gh-board/notes/t/note.md"
uninst --apply "$T/p71wt" > /dev/null || bad "p71 worktree copy uninstall exit"
uninst --apply "$P71" > /dev/null || bad "p71 main checkout uninstall exit"
check "kept for files left behind: the worktree's project files still ignored after the main checkout's uninstall" test -z "$(git -C "$T/p71wt" status --porcelain)"
check "kept for files left behind: the marker above the kept line names the worktree" grep -qF "files left in $(realpath "$T/p71wt");" "$P71/.git/info/exclude"


echo "== the project's own settings entries: install, uninstall, reinstall, uninstall keeps the file ignored"
P73="$T/p73"; mkdir -p "$P73"; git -C "$P73" init -q
inst --apply "$P73" > /dev/null || bad "p73 install exit"
python3 -I -c 'import json,sys; p=sys.argv[1]; d=json.load(open(p)); d.setdefault("permissions",{})["allow"]=["Bash(ls:*)"]; open(p,"w").write(json.dumps(d))' "$P73/.claude/settings.local.json"
uninst --apply "$P73" > /dev/null || bad "p73 uninstall exit"
inst --apply "$P73" > /dev/null || bad "p73 reinstall exit"
uninst --apply "$P73" > /dev/null || bad "p73 second uninstall exit"
check "own settings entries: after the second uninstall the settings file still ignored" test -z "$(git -C "$P73" status --porcelain)"

echo "== a line kept for a worktree copy's files: deleting it as the note says leaves the main checkout ignored"
P74="$T/p74"; mkdir -p "$P74"; git -C "$P74" init -q; git -C "$P74" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
inst --apply "$P74" > /dev/null || bad "p74 install exit"
git -C "$P74" worktree add -q "$T/p74wt" -b wt74; cp -a "$P74/.claude" "$T/p74wt/.claude"
mkdir -p "$T/p74wt/.claude/gh-board/notes/t"; echo x > "$T/p74wt/.claude/gh-board/notes/t/note.md"
uninst --apply "$T/p74wt" > /dev/null || bad "p74 worktree copy uninstall exit"
drop_kept() { python3 -I -c 'import sys; p, d = sys.argv[1], sys.argv[2]; l = open(p).read().split("\n")
out, i = [], 0
while i < len(l):
    if d in l[i] and l[i].startswith("# gh-board: kept by"): i += 2; continue
    out.append(l[i]); i += 1
open(p, "w").write("\n".join(out))' "$1" "$2"; }
rm -rf "$T/p74wt/.claude"; drop_kept "$P74/.git/info/exclude" "$(realpath "$T/p74wt")"
check "kept line for a worktree copy deleted by hand: the main checkout still healthy" test "$(status_rc "$P74")" = 0
uninst --apply "$P74" > /dev/null || bad "p74 uninstall exit"

echo "== uninstall killed after marking kept lines, files then removed: a rerun removes the lines too"
P75="$T/p75"; mkdir -p "$P75"; git -C "$P75" init -q; cp "$P75/.git/info/exclude" "$T/ex75"
inst --apply "$P75" > /dev/null || bad "p75 install exit"
mkdir -p "$P75/.claude/gh-board/notes/t"; echo x > "$P75/.claude/gh-board/notes/t/note.md"
k75="$(uninst "$P75" 2>&1 | step_of "mark the lines kept")"
check "kept lines: uninstall plans a step marking them" test -n "$k75"
set +e; GH_BOARD_FAILPOINT="step:$((k75 + 1))" uninst --apply "$P75" > /dev/null 2>&1; set -e
rm -rf "$P75/.claude/gh-board/notes"
uninst --apply "$P75" > /dev/null || bad "p75 uninstall rerun exit"
check "uninstall killed after marking, files removed, rerun: exclude file as before" cmp -s "$P75/.git/info/exclude" "$T/ex75"

echo "== failed install with an existing settings.local.json: uninstall restores its exact bytes"
P25="$T/p25"; mkdir -p "$P25/.claude"; git -C "$P25" init -q
printf '{"permissions":{"allow":["Bash(ls *)"]}}\r\n' > "$P25/.claude/settings.local.json"
before="$(state "$P25")"
fake_fail plugin install
check "p25: stopped (exit 3)" stops "$T/rb25.log" env PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P25"
uninst --apply "$P25" > "$T/u25a.log" || { cat "$T/u25a.log"; bad "p25 uninstall after the failed install"; }
check "p25: after uninstall, directory (settings bytes included) and registry as before" test "$before" = "$(state "$P25")"
inst --apply "$P25" > "$T/i25.log" || { cat "$T/i25.log"; bad "p25 install exit"; }
uninst --apply "$P25" > "$T/u25.log" || { cat "$T/u25.log"; bad "p25 uninstall exit"; }
check "p25: CRLF settings file byte-identical after install and uninstall" test "$before" = "$(state "$P25")"

echo "== wrong-typed files: a clean message, no traceback"
P26="$T/p26"; mkdir -p "$P26/.claude"; git -C "$P26" init -q; echo '[]' > "$P26/.claude/settings.local.json"
set +e; inst --apply "$P26" > "$T/i26.log" 2>&1; rc=$?; set -e
check "settings.local.json not an object: install refused with exit 1" test "$rc" = 1 -a -n "$(grep 'is not a JSON object' "$T/i26.log")"
check "settings.local.json not an object: nothing written" test ! -e "$P26/.claude/gh-board"
rm "$P26/.claude/settings.local.json"
inst --apply "$P26" > "$T/i26b.log" || { cat "$T/i26b.log"; bad "p26 install exit"; }
cp "$P26/.claude/gh-board/manifest.json" "$T/m26.saved"
for bad_manifest in 'null' '[]' "$(python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); d["layout"]="1"; print(json.dumps(d))' "$T/m26.saved")" \
    "$(python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); d["layout"]=2; print(json.dumps(d))' "$T/m26.saved")"; do
  printf '%s' "$bad_manifest" > "$P26/.claude/gh-board/manifest.json"
  rc="$(status_rc "$P26")"
  check "manifest ${bad_manifest:0:20}...: status exit 1, no traceback" test "$rc" = 1 -a -z "$(grep Traceback "$T/status.log")" -a -n "$(grep 'manifest.json' "$T/status.log")"
done
cp "$T/m26.saved" "$P26/.claude/gh-board/manifest.json"

echo "== an installed directory copied into another repo (without its .git)"
MONO="$T/mono"; mkdir -p "$MONO"; git -C "$MONO" init -q
printf '/build/\n' > "$MONO/.git/info/exclude"
(cd "$P26" && tar --exclude=.git -cf - .) | (mkdir -p "$MONO/sub" && cd "$MONO/sub" && tar -xf -)
monoex="$(sha256sum < "$MONO/.git/info/exclude")"
set +e; inst --repair --apply "$MONO/sub" > "$T/mono-r.log" 2>&1; rc=$?; inst --upgrade --apply "$MONO/sub" > "$T/mono-u.log" 2>&1; rc2=$?; set -e
check "inside another repo: repair and upgrade refused, naming the repo top" test "$rc $rc2" = "1 1" -a -n "$(grep "install there instead: $MONO" "$T/mono-r.log")"
uninst --apply "$MONO/sub" > "$T/mono-un.log" || { cat "$T/mono-un.log"; bad "inside another repo: uninstall exit"; }
check "inside another repo: uninstall leaves that repo's exclude file alone" test "$monoex" = "$(sha256sum < "$MONO/.git/info/exclude")"
check "inside another repo: nothing of gh-board left there (.claude was there before)" test -d "$MONO/sub/.claude" -a -z "$(ls -A "$MONO/sub/.claude")"
check "inside another repo: the original still healthy" test "$(status_rc "$P26")" = 0
uninst --apply "$P26" > "$T/u26.log" || { cat "$T/u26.log"; bad "p26 uninstall exit"; }

echo "== a moved directory and a newer source: upgrade moves it and fixes the move"
P27="$T/p27"; mkdir -p "$P27"; git -C "$P27" init -q
inst --apply "$P27" > "$T/i27.log" || { cat "$T/i27.log"; bad "p27 install exit"; }
M27="$(mf "$P27" marketplace)"; P27M="$T/p27moved"; mv "$P27" "$P27M"
setver 9.9.30
check "moved, newer source: status suggests --upgrade" test "$(status_rc "$P27M")" = 4 -a -n "$(grep 'Fix: install.sh --upgrade' "$T/status.log")"
set +e; inst --repair --apply "$P27M" > "$T/r27.log" 2>&1; rc=$?; set -e
check "moved, newer source: repair refused, points to --upgrade" test "$rc" = 1 -a -n "$(grep 'Or run --upgrade' "$T/r27.log")"
inst --upgrade --apply "$P27M" > "$T/up27.log" || { cat "$T/up27.log"; bad "p27 upgrade exit"; }
check "moved, newer source: upgraded, status healthy" test "$(status_rc "$P27M")" = 0
check "moved, newer source: loads its 9.9.30 snapshot at the new place" test "$(session_hooks "$P27M")" = "$P27M/.claude/gh-board/dist/9.9.30/plugin/hooks/hooks.json"
check "moved, newer source: the old folder's dead registration removed" reg_lacks "$M27"
check "moved, newer source: snapshots other than 9.9.30 removed" test "$(ls "$P27M/.claude/gh-board/dist")" = 9.9.30
uninst --apply "$P27M" > "$T/u27.log" || { cat "$T/u27.log"; bad "p27 uninstall exit"; }
check "p27: empty again (only .git)" test "$(ls -A "$P27M")" = ".git"

echo "== a tracked settings.local.json: install refused"
P28="$T/p28"; mkdir -p "$P28/.claude"; git -C "$P28" init -q; echo '{}' > "$P28/.claude/settings.local.json"; git -C "$P28" add -f .claude/settings.local.json
before="$(state "$P28")"
check "tracked settings.local.json: install refused" refused "$P28" "is tracked by git"
check "tracked settings.local.json: nothing changed" test "$before" = "$(state "$P28")"


echo "== marketplace name taken by a live folder, then the original moved: the live registration stays"
P29="$T/p29"; mkdir -p "$P29"; git -C "$P29" init -q
inst --apply "$P29" > "$T/i29.log" || { cat "$T/i29.log"; bad "p29 install exit"; }
M29="$(mf "$P29" marketplace)"; P29X="$T/p29other"; cp -a "$P29" "$P29X"
(cd "$P29X" && claude plugin marketplace add "$P29X/.claude/gh-board/dist/$(mf "$P29" version)" --scope local) > /dev/null 2>&1
P29M="$T/p29moved"; mv "$P29" "$P29M"
inst --repair --apply "$P29M" > "$T/r29.log" || { cat "$T/r29.log"; bad "p29 moved repair exit"; }
check "p29 moved: repaired, status healthy" test "$(status_rc "$P29M")" = 0
check "p29 moved: the other folder's live registration of the old name kept" test "$(registered | grep "^$M29 " | cut -d' ' -f2-)" = "$P29X/.claude/gh-board/dist/$(mf "$P29M" version)"
uninst --apply "$P29M" > "$T/u29.log" || { cat "$T/u29.log"; bad "p29 uninstall exit"; }
uninst --apply "$P29X" > "$T/u29x.log" || { cat "$T/u29x.log"; bad "p29 other uninstall exit"; }
check "p29 other folder: its own registration removed on uninstall" reg_lacks "$M29"

echo "== a copy whose original still exists but lost its snapshot: the copy's repair keeps the original's registration"
P35="$T/p35"; mkdir -p "$P35"; git -C "$P35" init -q
inst --apply "$P35" > "$T/i35.log" || { cat "$T/i35.log"; bad "p35 install exit"; }
M35="$(mf "$P35" marketplace)"; P35C="$T/p35copy"; cp -a "$P35" "$P35C"
chmod -R u+w "$P35/.claude/gh-board/dist"; rm -rf "$P35/.claude/gh-board/dist"
inst --repair --apply "$P35C" > "$T/r35c.log" || { cat "$T/r35c.log"; bad "p35 copy repair exit"; }
check "original alive, snapshot gone: its registration kept by the copy's repair" reg_has "$M35"
inst --repair --apply "$P35" > "$T/r35.log" || { cat "$T/r35.log"; bad "p35 repair exit"; }
check "original repaired afterwards: healthy" test "$(status_rc "$P35")" = 0
uninst --apply "$P35C" > "$T/u35c.log" || { cat "$T/u35c.log"; bad "p35 copy uninstall exit"; }
uninst --apply "$P35" > "$T/u35.log" || { cat "$T/u35.log"; bad "p35 uninstall exit"; }

echo "== unsafe layouts: refused before anything is written"
P32="$T/p32"; mkdir -p "$P32/.claude" "$T/elsewhere"; git -C "$P32" init -q; ln -s "$T/elsewhere" "$P32/.claude/gh-board"
before="$(state "$P32")"
check "symlinked .claude/gh-board: install refused" refused "$P32" "is a symlink"
check "symlinked .claude/gh-board: nothing written, here or where it points" test "$before" = "$(state "$P32")" -a -z "$(ls -A "$T/elsewhere")"
P33="$T/p33"; mkdir -p "$P33"; git -C "$P33" init -q
inst --apply "$P33" > "$T/i33.log" || { cat "$T/i33.log"; bad "p33 install exit"; }
git -C "$P33" add -f .claude/settings.local.json
set +e; inst --repair --apply "$P33" > "$T/r33.log" 2>&1; rc=$?; inst --upgrade --apply "$P33" > "$T/up33.log" 2>&1; rc2=$?; set -e
check "settings.local.json tracked after install: repair and upgrade refused" test "$rc $rc2" = "1 1" -a -n "$(grep 'is tracked by git' "$T/up33.log")"
check "settings.local.json tracked: status names the manual fix" test "$(status_rc "$P33")" = 4 -a -n "$(grep "Fix by hand: untrack it: git -C $P33 rm --cached" "$T/status.log")"
git -C "$P33" rm -q --cached .claude/settings.local.json
uninst --apply "$P33" > "$T/u33.log" || { cat "$T/u33.log"; bad "p33 uninstall exit"; }
PB="$T/pbare"; git init -q --bare "$PB.git"; git -C "$PB.git" worktree add -q "$PB-wt" -b w 2>/dev/null || true   # needs git 2.42+ on an empty bare repo
check "worktree of a bare repo: refused" refused "$PB-wt" "whose main checkout git cannot name"

echo "== leftovers of a killed run (no manifest): install names each, with its command"
P36="$T/p36"; mkdir -p "$P36/.claude/gh-board/dist/9.9.1/plugin"; git -C "$P36" init -q; chmod -R a-w "$P36/.claude/gh-board/dist/9.9.1"
before="$(state "$P36")"
check "killed run leftovers: install refused" refused "$P36" "has gh-board leftovers but no manifest"
check "killed run leftovers: the remove command is printed" grep -qF "chmod -R u+w $P36/.claude/gh-board/dist/9.9.1 && rm -rf $P36/.claude/gh-board/dist/9.9.1" "$T/refuse.log"
check "killed run leftovers: nothing changed" test "$before" = "$(state "$P36")"
chmod -R u+w "$P36/.claude/gh-board/dist/9.9.1" && rm -rf "$P36/.claude/gh-board/dist/9.9.1"

echo "== reinstall after an uninstall that kept project files: the kept exclude lines become gh-board's again"
P39="$T/p39"; mkdir -p "$P39"; git -C "$P39" init -q; ex39="$(sha256sum < "$P39/.git/info/exclude")"
inst --apply "$P39" > "$T/i39.log" || { cat "$T/i39.log"; bad "p39 install exit"; }
mkdir -p "$P39/.claude/gh-board/notes/t"; echo x > "$P39/.claude/gh-board/notes/t/note.md"
uninst --apply "$P39" > "$T/u39.log" || { cat "$T/u39.log"; bad "p39 uninstall exit"; }
check "kept for files left behind: the marker above the kept line names this directory" grep -qF "files left in $(realpath "$P39");" "$P39/.git/info/exclude"
inst --apply "$P39" > "$T/i39b.log" || { cat "$T/i39b.log"; bad "p39 reinstall exit"; }
check "reinstall: its kept lines are gh-board's own again (no kept marker left)" test -z "$(grep -F "files left in" "$P39/.git/info/exclude")"
rm -rf "$P39/.claude/gh-board/notes"
uninst --apply "$P39" > "$T/u39b.log" || { cat "$T/u39b.log"; bad "p39 second uninstall exit"; }
check "reinstall: after the last uninstall the exclude file is as before the first install" test "$ex39" = "$(sha256sum < "$P39/.git/info/exclude")"

echo "== a broken .git file: a git error, not \"no repo\""
P38="$T/p38"; mkdir -p "$P38"; git -C "$P38" init -q
inst --apply "$P38" > "$T/i38.log" || { cat "$T/i38.log"; bad "p38 install exit"; }
mv "$P38/.git" "$T/p38.git"; echo "gitdir: $T/nowhere/.git" > "$P38/.git"
check "broken .git file: status exit 4, names the git error" test "$(status_rc "$P38")" = 4 -a -n "$(grep 'could not be checked: git cannot read' "$T/status.log")"
P38B="$T/p38b"; mkdir -p "$P38B"; echo "gitdir: $T/nowhere/.git" > "$P38B/.git"
check "broken .git file: install refused" refused "$P38B" "git cannot read the repository"
rm "$P38/.git"; mv "$T/p38.git" "$P38/.git"
uninst --apply "$P38" > "$T/u38.log" || { cat "$T/u38.log"; bad "p38 uninstall exit"; }

echo "== SIGHUP (terminal closed): the run stops after the current step; under nohup it goes on"
cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
case "\$*" in "plugin install"*) touch "$T/in-install"; sleep 8 ;; esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"
P40="$T/p40"; mkdir -p "$P40"; git -C "$P40" init -q
before="$(state "$P40")"; rm -f "$T/in-install"
PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P40" > "$T/hup.log" 2>&1 & hpid=$!
for _ in $(seq 600); do [ -e "$T/in-install" ] && break; sleep 0.2; done
kill -HUP "$hpid" 2>/dev/null || true; set +e; wait "$hpid"; rc=$?; set -e
check "SIGHUP: exit 3, stopped before the next step" test "$rc" = 3 -a -n "$(grep 'interrupted: stopped before the step' "$T/hup.log")"
check "SIGHUP: says it stops after the current step" grep -q "stopping after the current step" "$T/hup.log"
check "SIGHUP: the step it was in finished (the plugin is installed)" has_rec "$(mf "$P40" pluginId)" "$P40"
inst --apply "$P40" > "$T/hup2.log" 2>&1 || { cat "$T/hup2.log"; bad "SIGHUP: rerun exit"; }
check "SIGHUP: a rerun finishes it, healthy" test "$(status_rc "$P40")" = 0
uninst --apply "$P40" > "$T/u40a.log" || { cat "$T/u40a.log"; bad "p40 uninstall exit"; }
check "SIGHUP: after uninstall, directory and registry as before" test "$before" = "$(state "$P40")"
rm -f "$T/in-install"
PATH="$T/fakebin:$PATH" nohup "$SRC/install.sh" --apply "$P40" > "$T/nohup.log" 2>&1 & hpid=$!
for _ in $(seq 600); do [ -e "$T/in-install" ] && break; sleep 0.2; done
kill -HUP "$hpid" 2>/dev/null || true; set +e; wait "$hpid"; rc=$?; set -e
check "nohup: run completes despite SIGHUP" test "$rc" = 0 -a "$(status_rc "$P40")" = 0
uninst --apply "$P40" > "$T/u40.log" || { cat "$T/u40.log"; bad "p40 uninstall exit"; }

echo "== a closed terminal or Ctrl-C, twice: the second stops gh-board at once; the running claude call still finishes"
cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
case "\$*" in
  "plugin install"*) touch "$T/in-install"; sleep 8; "$real" "\$@"; rc=\$?; touch "$T/install-done"; exit \$rc ;;
esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"
# signals go to the whole process group, as a terminal sends them; setsid gives the run its own group
for sig in HUP INT; do
  P41="$T/p41-$sig"; mkdir -p "$P41"; git -C "$P41" init -q
  before="$(state "$P41")"; rm -f "$T/in-install" "$T/install-done"
  # Ctrl-C reaches a foreground run only: a background job starts with SIGINT ignored, so reset it
  PATH="$T/fakebin:$PATH" setsid python3 -I -c 'import os, signal, sys
signal.signal(signal.SIGINT, signal.SIG_DFL); os.execv(sys.argv[1], sys.argv[1:])' \
    "$SRC/install.sh" --apply "$P41" > "$T/sig-$sig.log" 2>&1 & hpid=$!
  wait_for "$T/in-install" || bad "SIG$sig: plugin install never started"
  kill -"$sig" -- -"$hpid" 2>/dev/null || true; sleep 1; kill -"$sig" -- -"$hpid" 2>/dev/null || true
  set +e; wait "$hpid"; rc=$?; set -e
  check "SIG$sig twice: the first interrupt is announced (stops after the current step)" grep -q "stopping after the current step" "$T/sig-$sig.log"
  check "SIG$sig twice: exit 3 at once, before the running claude call ended" test "$rc" = 3 -a ! -e "$T/install-done"
  check "SIG$sig twice: says it stopped at once" grep -q "stopped at once" "$T/sig-$sig.log"
  set +e; inst --apply "$P41" > "$T/sig1-$sig.log" 2>&1; rc=$?; set -e
  check "SIG$sig twice: a rerun while the claude call it left still runs is refused (that call holds the lock)" test "$rc" = 1 -a ! -e "$T/install-done" -a -n "$(grep 'claude call it left running' "$T/sig1-$sig.log")"
  check "SIG$sig twice: the claude call it left still finishes by itself" wait_for "$T/install-done"
  inst --apply "$P41" > "$T/sig2-$sig.log" 2>&1 || { cat "$T/sig2-$sig.log"; bad "SIG$sig: rerun exit"; }
  check "SIG$sig twice: a rerun finishes it, healthy" test "$(status_rc "$P41")" = 0
  uninst --apply "$P41" > /dev/null || bad "p41 uninstall exit"
  check "SIG$sig twice: after uninstall, directory and registry as before" test "$before" = "$(state "$P41")"
done

echo "== an interrupt while waiting for the registry lock: stops at once, nothing changed"
P47="$T/p47"; mkdir -p "$P47"; git -C "$P47" init -q; before="$(state "$P47")"
flock "$CLAUDE_CONFIG_DIR" sleep 30 & lp=$!; sleep 1
setsid "$SRC/install.sh" --apply "$P47" > "$T/l47.log" 2>&1 & hpid=$!
for _ in $(seq 100); do grep -q "waiting for another run (gh-board" "$T/l47.log" && break; sleep 0.2; done
kill -TERM -- -"$hpid" 2>/dev/null || true; set +e; wait "$hpid"; rc=$?; set -e; kill "$lp" 2>/dev/null || true; wait "$lp" 2>/dev/null || true
check "interrupt while waiting for the lock: exit 3, says nothing was changed" test "$rc" = 3 -a -n "$(grep 'interrupted while waiting.*nothing was changed' "$T/l47.log")"
check "interrupt while waiting for the lock: directory and registry as before" test "$before" = "$(state "$P47")"

echo "== a hung claude call is stopped at the timeout, with what it started"
cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
# a grandchild in the call's process group, and one that left it (setsid): both hold the output
case "\$*" in "plugin install"*)
  sleep 300 & echo \$! > "$T/gc-group.pid"; setsid sleep 300 & echo \$! > "$T/gc-escaped.pid"; sleep 300 ;; esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"
P48="$T/p48"; mkdir -p "$P48"; git -C "$P48" init -q; before="$(state "$P48")"
t0=$SECONDS; set +e; GH_BOARD_CLI_TIMEOUT=30 PATH="$T/fakebin:$PATH" "$SRC/install.sh" --apply "$P48" > "$T/to48.log" 2>&1; rc=$?; set -e
took=$((SECONDS - t0)); kill -0 "$(cat "$T/gc-group.pid")" 2>/dev/null && left=1 || left=""
kill "$(cat "$T/gc-group.pid")" "$(cat "$T/gc-escaped.pid")" 2>/dev/null || true
check "timeout: the hung call is stopped and the run stops (exit 3)" test "$rc" = 3
uninst --apply "$P48" > /dev/null || bad "p48 uninstall exit"
check "timeout, then uninstall: directory and registry as before" test "$before" = "$(state "$P48")"
check "timeout: says which call did not finish" grep -q '`claude plugin install.*did not finish within 30 s' "$T/to48.log"
check "timeout: done within 200 s, though an escaped grandchild still holds the output" test "$took" -lt 200
check "timeout: the hung call's own child processes are killed" test -z "$left"
for v in abc 0 86401 '²'; do
  set +e; GH_BOARD_CLI_TIMEOUT="$v" inst --status "$P48" > "$T/tov.log" 2>&1; rc=$?; set -e
  check "GH_BOARD_CLI_TIMEOUT=$v: exit 2, no traceback" test "$rc" = 2 -a -z "$(grep Traceback "$T/tov.log")"
done

echo "== a moved directory's upgrade interrupted while it leaves the old place: a rerun finishes it"
P49="$T/p49"; mkdir -p "$P49"; git -C "$P49" init -q
inst --apply "$P49" > /dev/null || bad "p49 install exit"
old49="$(mf "$P49" marketplace)"; mv "$P49" "$T/p49m"; P49="$T/p49m"; setver 9.9.49
session_hooks "$P49" > /dev/null || true   # a record of the old plugin id here
check "p49: a session left a record of the old plugin id" has_rec "gh-board@$old49" "$P49"
cat > "$T/fakebin/claude" <<EOF
#!/usr/bin/env bash
case "\$*" in "plugin uninstall gh-board@$old49"*) touch "$T/in-leave"; sleep 3 ;; esac
exec "$real" "\$@"
EOF
chmod +x "$T/fakebin/claude"; rm -f "$T/in-leave"
PATH="$T/fakebin:$PATH" setsid "$SRC/install.sh" --upgrade --apply "$P49" > "$T/leave49.log" 2>&1 & hpid=$!
wait_for "$T/in-leave" || bad "p49: the upgrade never reached the old record's removal"
kill -HUP -- -"$hpid" 2>/dev/null || true; set +e; wait "$hpid"; rc=$?; set -e
check "interrupted while leaving the old place: exit 3, the upgrade pending" test "$rc" = 3 -a "$(mf "$P49" pending)" = "upgrade to 9.9.49"
check "interrupted while leaving the old place: the old place's registration still there for the rerun" reg_has "$old49"
inst --upgrade --apply "$P49" > "$T/leave49b.log" 2>&1 || { cat "$T/leave49b.log"; bad "p49 upgrade rerun"; }
check "interrupted while leaving the old place, rerun: healthy at 9.9.49" test "$(status_rc "$P49")" = 0 -a "$(loaded "$P49")" = "$P49/.claude/gh-board/dist/9.9.49/plugin"
check "interrupted while leaving the old place, rerun: the dead registration and the old record removed" reg_lacks "$old49"
check "interrupted while leaving the old place, rerun: no record of the old plugin id here" lacks_rec "gh-board@$old49" "$P49"
uninst --apply "$P49" > /dev/null 2>&1 || bad "p49 uninstall exit"

echo "== output pipe closed (| head): the run carries on"
P42="$T/p42"; mkdir -p "$P42"; git -C "$P42" init -q
( set +e; inst --apply "$P42" 2>&1; echo $? > "$T/pipe.rc" ) | head -n1 > /dev/null
check "pipe closed: install exit 0" test "$(cat "$T/pipe.rc")" = 0
check "pipe closed: installed and healthy" test "$(status_rc "$P42")" = 0
( set +e; uninst --apply "$P42" 2>&1; echo $? > "$T/pipe.rc" ) | head -n1 > /dev/null
check "pipe closed: uninstall exit 0, nothing left" test "$(cat "$T/pipe.rc")" = 0 -a -z "$(git -C "$P42" status --porcelain -uall)"

echo "== git answering in another language or as git 1.x; GIT_DIR set by the caller"
mkdir -p "$T/gitbin"; realgit="$(command -v git)"
cat > "$T/gitbin/git" <<EOF
#!/usr/bin/env bash
# real git, its "not a git repository" message translated unless LC_ALL=C, or capitalised as git 1.x
o="\$(mktemp)"; e="\$(mktemp)"; "$realgit" "\$@" > "\$o" 2> "\$e"; rc=\$?
cat "\$o"
if [ -n "\${GIT_STUB_OLD:-}" ]; then sed 's/not a git repository/Not a git repository/' "\$e" >&2
elif [ "\${LC_ALL:-}" != C ]; then sed 's/not a git repository/kein Git-Repository/' "\$e" >&2
else cat "\$e" >&2; fi
rm -f "\$o" "\$e"; exit \$rc
EOF
chmod +x "$T/gitbin/git"
for mode in translated old; do
  P43="$T/p43-$mode"; mkdir -p "$P43"     # not a git repo
  if [ "$mode" = old ]; then stub=(GIT_STUB_OLD=1); else stub=(-u LC_ALL); fi
  set +e; env "${stub[@]}" PATH="$T/gitbin:$PATH" "$SRC/install.sh" --apply "$P43" > "$T/i43.log" 2>&1; rc=$?; set -e
  check "git $mode: a non-git directory installs (exit 0)" test "$rc" = 0
  uninst --apply "$P43" > /dev/null 2>&1 || true
done
P43="$T/p43"; mkdir -p "$P43"; O43="$T/o43"; mkdir -p "$O43"; git -C "$O43" init -q; osnap="$(snap "$O43")"
GIT_DIR="$O43/.git" inst --apply "$P43" > "$T/i43.log" 2>&1 || { cat "$T/i43.log"; bad "GIT_DIR: install exit"; }
check "GIT_DIR from the caller: the other repository untouched" test "$osnap" = "$(snap "$O43")"
check "GIT_DIR from the caller: the target treated as the non-git folder it is" grep -q "not a git work tree" "$T/i43.log"
GIT_DIR="$O43/.git" uninst --apply "$P43" > /dev/null 2>&1 || bad "GIT_DIR: uninstall exit"
check "GIT_DIR from the caller: target empty again, the other repository untouched" test -z "$(ls -A "$P43")" -a "$osnap" = "$(snap "$O43")"

echo "== leftover remove command works for a path with a quote"
P44="$T/p4'4"; mkdir -p "$P44/.claude/gh-board/dist/9.9.9/plugin"; chmod -R a-w "$P44/.claude/gh-board/dist/9.9.9"
check "quoted path: install refused, naming the leftover" refused "$P44" "plugin snapshot"
cmd="$(sed -n 's/^ *plugin snapshot .*: \(chmod -R .*\)$/\1/p' "$T/refuse.log")"
bash -c "$cmd" > /dev/null 2>&1 || true
check "quoted path: the printed command removes the leftover" test -n "$cmd" -a ! -e "$P44/.claude/gh-board/dist/9.9.9"


echo "== a symlinked .claude leads to another directory's install: refused"
A46="$T/p46a"; B46="$T/p46b"; mkdir -p "$A46" "$B46"; git -C "$A46" init -q; git -C "$B46" init -q
inst --apply "$A46" > /dev/null || bad "p46a install exit"
ln -s "$A46/.claude" "$B46/.claude"; asnap="$(state "$A46")"
set +e; uninst --apply "$B46" > "$T/u46.log" 2>&1; rc=$?; set -e
check "symlinked .claude: uninstall refused (exit 1)" test "$rc" = 1
check "symlinked .claude: refusal names the symlink" grep -q "is a symlink" "$T/u46.log"
check "symlinked .claude: status exit 4" test "$(status_rc "$B46")" = 4
check "symlinked .claude: the other directory's install untouched" test "$asnap" = "$(state "$A46")"
rm "$B46/.claude"; uninst --apply "$A46" > /dev/null || bad "p46a uninstall exit"

echo "== a kill -9 in the middle of a file write leaves the old bytes or the new, never a cut file"
setver 9.9.51
P50="$T/p50"; mkdir -p "$P50"; git -C "$P50" init -q
inst --apply "$P50" > /dev/null || bad "p50 install exit"
setver 9.9.52
set +e; GH_BOARD_FAILPOINT=write:manifest.json inst --upgrade --apply "$P50" > "$T/k50.log" 2>&1; rc=$?; set -e
check "killed at the manifest write: killed (exit 137)" test "$rc" = 137
check "killed at the manifest write: the manifest is still valid JSON, at the old version" test "$(mf "$P50" version 2>/dev/null)" = 9.9.51
check "killed at the manifest write: status exit 4, names the temp file left" test "$(status_rc "$P50")" = 4 -a -n "$(grep 'temp file' "$T/status.log")"
inst --upgrade --apply "$P50" > "$T/u50.log" 2>&1 || { cat "$T/u50.log"; bad "p50 upgrade rerun"; }
check "killed at the manifest write: a rerun completes the upgrade (9.9.52, healthy)" test "$(mf "$P50" version)" = 9.9.52 -a "$(status_rc "$P50")" = 0
check "killed at the manifest write: the temp file the kill left is gone" test -z "$(find "$P50/.claude" -name '*.gh-board-tmp')"
uninst --apply "$P50" > /dev/null || bad "p50 uninstall exit"

P51="$T/p51"; mkdir -p "$P51"; git -C "$P51" init -q; printf '*.log\nbuild/' > "$P51/.git/info/exclude"; cp "$P51/.git/info/exclude" "$T/ex51"
inst --apply "$P51" > /dev/null || bad "p51 install exit"
set +e; GH_BOARD_FAILPOINT=write:exclude uninst --apply "$P51" > "$T/k51.log" 2>&1; rc=$?; set -e
check "killed at the exclude-file write: killed (exit 137)" test "$rc" = 137
check "killed at the exclude-file write: the project's patterns are still there" test "$(grep -cxE '\*\.log|build/' "$P51/.git/info/exclude")" = 2
check "killed during uninstall: status says the uninstall did not finish (exit 4)" test "$(status_rc "$P51")" = 4 -a -n "$(grep 'uninstall) did not finish' "$T/status.log")"
check "killed during uninstall: install refuses until it is finished" refused "$P51" "an uninstall did not finish"
uninst --apply "$P51" > "$T/u51.log" 2>&1 || { cat "$T/u51.log"; bad "p51 uninstall rerun"; }
check "killed at the exclude-file write: a rerun finishes, the exclude file byte-identical to before" cmp -s "$P51/.git/info/exclude" "$T/ex51"
check "killed at the exclude-file write: no temp file left" test -z "$(find "$P51/.git/info" -name '*.gh-board-tmp')"

P52="$T/p52"; mkdir -p "$P52/.claude"; git -C "$P52" init -q
printf '{\r\n  "env": {"MY_VAR": "1"}\r\n}\r\n' > "$P52/.claude/settings.local.json"; cp "$P52/.claude/settings.local.json" "$T/sl52"
set +e; GH_BOARD_FAILPOINT=write:manifest.json inst --apply "$P52" > "$T/k52.log" 2>&1; rc=$?; set -e
check "killed at the first manifest write: killed (exit 137), settings.local.json untouched" test "$rc" = 137 -a "$(sha256sum < "$P52/.claude/settings.local.json")" = "$(sha256sum < "$T/sl52")"
check "killed at the first manifest write: no manifest, a temp file left" test ! -e "$P52/.claude/gh-board/manifest.json" -a -n "$(find "$P52/.claude" -name '*.gh-board-tmp')"
inst --apply "$P52" > "$T/i52.log" 2>&1 || { cat "$T/i52.log"; bad "p52 install after the kill"; }
check "killed at the first manifest write: the next install removes the temp file and completes" test -z "$(find "$P52/.claude" -name '*.gh-board-tmp')" -a "$(status_rc "$P52")" = 0
uninst --apply "$P52" > /dev/null || bad "p52 uninstall exit"
check "killed at the first manifest write: after uninstall, settings.local.json byte-identical" cmp -s "$P52/.claude/settings.local.json" "$T/sl52"
check "killed at the first manifest write: after uninstall, gh-board's own folders are gone" test ! -e "$P52/.claude/gh-board"


echo "== kill -9 after the CLI changed settings.local.json: a rerun finishes the install, or uninstall restores the bytes"
for how in rerun uninstall; do
  P53="$T/p53-$how"; mkdir -p "$P53/.claude"; git -C "$P53" init -q
  printf '{\r\n  "env": {"MY_VAR": "1"}\r\n}\r\n' > "$P53/.claude/settings.local.json"; cp "$P53/.claude/settings.local.json" "$T/sl53"
  before="$(state "$P53")"
  k="$(inst "$P53" | step_of 'claude plugin install')"
  set +e; GH_BOARD_FAILPOINT="step:$((k + 1))" inst --apply "$P53" > "$T/k53.log" 2>&1; rc=$?; set -e
  check "killed after plugin install ($how): killed (exit 137), the CLI had changed settings.local.json" test "$rc" = 137 -a "$(sha256sum < "$P53/.claude/settings.local.json")" != "$(sha256sum < "$T/sl53")"
  check "killed install ($how): status says the install did not finish (exit 4)" test "$(status_rc "$P53")" = 4 -a -n "$(grep 'install) did not finish' "$T/status.log")"
  if [ "$how" = rerun ]; then
    inst --apply "$P53" > "$T/i53.log" 2>&1 || { cat "$T/i53.log"; bad "p53 install rerun"; }
    check "killed install: a rerun completes it, healthy" test "$(status_rc "$P53")" = 0
  fi
  uninst --apply "$P53" > "$T/u53.log" || { cat "$T/u53.log"; bad "p53 uninstall exit"; }
  check "killed install ($how), then uninstall: directory (settings bytes included) and registry as before" test "$before" = "$(state "$P53")"
done

echo "== runs in two directories queue on Claude Code's plugin registry"
P54="$T/p54"; mkdir -p "$P54"; git -C "$P54" init -q
flock "$CLAUDE_CONFIG_DIR" sleep 8 & lp=$!; sleep 1
t0=$SECONDS; inst --apply "$P54" > "$T/l54.log" 2>&1 || { cat "$T/l54.log"; bad "p54 install exit"; }; took=$((SECONDS - t0)); wait "$lp" || true
check "registry lock: a second run waits for the first" test "$took" -ge 6 -a "$(grep -c 'waiting for another run (gh-board' "$T/l54.log")" = 1
check "registry lock: then it completes, healthy" test "$(status_rc "$P54")" = 0
uninst --apply "$P54" > /dev/null || bad "p54 uninstall exit"

echo "== nothing of gh-board left in the registry"
check "no gh-board marketplace registered" test -z "$(registered | grep '^gh-board' || true)"
check "no gh-board plugin records" no_recs

echo "installer-e2e: $fails failure(s)"
[ "$fails" -eq 0 ]
