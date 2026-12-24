# Changelog

## 0.5.0

- Organizations' boards: `gh-board init BOARD --number N --org ORG` binds a repo to an
  organization's Project. The config gets `"org"`; `"owner"` stays the gh login. Existing
  configs keep working unchanged.
- One read path for every board: `repositoryOwner(login)`. Each answer is checked: the gh
  login, the owner's kind (user or organization) and login, the Project's own owner, then the
  checks as before. A wrong kind or login is a stop (exit 3). A "no such Project" answer names
  the gh login when it is not the config's.
- Never list: also `"Owner/N"` entries. A plain number is a Project of the logged-in user and
  never names an organization's.
- On an organization's board gh-board also scans its own lines (the Owner line it writes, a
  note's header): every member sees them. A private machine name refuses the write; pass
  `--machine`.
- Guard: on an organization's board, `gh project` reads need `--owner ORG` (`@me` is refused).

## 0.4.0

- A session reads only its own repo's board. The guard (in a folder where gh-board is
  installed):
  - lets `gh project view`, `item-list` and `field-list` run only for this folder's board (its
    number, with `--owner @me` or the board's owner). `gh project list` is refused (it shows
    every board), and so is a call without `--owner`;
  - refuses a path into `~/.config/gh-board` other than this folder's board config: another
    board's config, `never.json`, the folder itself, or a glob, variable or relative path after
    `cd` that may reach them. This covers Bash and now Read, Grep and Glob too (added to the
    hook's matcher).

  This folder's board is the one bound to its repo, as gh-board picks it; a folder without one
  reads no board.
- `--override` on another repo's board needs a person: a `y` typed on the terminal. Without it
  (a session has no terminal): stop, exit 3, nothing sent.
- The Project must be linked to the config's repo on GitHub. `init` refuses an unlinked Project
  (exit 1), and every command stops (exit 3) if the link is missing. Link it from the repo's
  Projects tab. This stops `init` from binding a repo to another repo's board with the same
  number.
- The installer's smoke check lets `gh pr list` through (it was `gh project list`, now refused).

## 0.3.0

- Privacy scan: before a write, gh-board scans the text the caller gives:
  - the title and the body (a file or stdin) of `add`;
  - a note (`note`, `done --note-file`), a `--not-needed` reason, an Owner-line `--note`;
  - for `edit`, the lines that are new or changed against the body on the board.

  A hit refuses the write: exit 1, nothing sent, the rule and place shown, never the text. The
  scan reads two sources:
  - the rules in `plugin/privacy-rules` (home paths, session links and ids, UUIDs, emails,
    Tailscale names and addresses, credentials, board node ids);
  - each private-names list that exists: `~/.config/gh-board/private-names`,
    `~/.config/devproc/private-names`, and `privacy-local` in the repo's git folder.

  gh-board's own lines (the Owner line with its machine, a note header) and text already on
  GitHub are not scanned. `--override` does not skip it.
- Config: an optional `"allow"` list of `{"rule", "text", "reason"}`. A person lets one rule's
  exact text through. There is no flag for it.
- The privacy rules moved from `tools/` to `plugin/privacy-rules` and each got a name. The git
  hooks read them there: run `tools/install-hooks.sh` again in a clone.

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
