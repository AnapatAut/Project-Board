# Changelog

## 0.2.2

- Load without a restart: after an install or an upgrade, run `/reload-plugins` in open Claude
  Code sessions in the folder (or start a new session). The installer says so after both.
- Guard: its hook has `"onFailure": "block"`. A guard that exits with an error, times out or
  finds no `python3` now blocks Bash, Edit, Write and MCP calls instead of letting them run
  unguarded. A missing guard script already blocked them.

## 0.2.1

- Guard: a redirect is refused only when its target is in gh-board's configs or install, or,
  in a command that names them, when the guard cannot tell the target (a variable, a glob, a
  relative path after `cd`). Before, any `>` in such a command was refused, `2>&1` and
  `2>/dev/null` too.
- Guard: heredoc text is checked by what reads it. A shell runs it, so it is checked as
  commands; `cat` and `tee` take it as text, so text that only mentions those folders passes.
  Before, each line of it was checked as a command.

## 0.2.0

- `note ITEM --body-file F --as NAME [--since SHA]`: add a dated note, signed with the session,
  above the item's `Links:` line. Every byte of the body around it stays as it was (CRLF too).
  Refused: an empty note, a line starting `Owner:` or `Links:` or looking like a note header,
  control or bidi characters, a body that would pass 65,000 characters (it says how many are
  left), and with `--since`, a body changed since `show`. The owner rule is the same as for
  `edit`. The same note again prints `already there` and writes nothing, so a rerun after
  exit 4 is safe.
- `done ITEM --note-file F --as NAME`: Done and the close note in one write.
- Upgrade a folder from 0.1.0: `./install.sh --upgrade --apply DIR`, then restart its sessions.

## 0.1.0

- First release: `list`, `show`, `add`, `status`, `order`, `owner`, `done`, `edit`, `check`,
  `init`, for planning boards made of draft items in a private GitHub Project (v2).
- Per-folder install as a Claude Code plugin (`install.sh`, `uninstall.sh`): the `gh-board`
  command, a skill with the board rules, a session-start line, and a guard that refuses raw
  Project writes and edits to gh-board's configs.
