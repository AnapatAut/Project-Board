# gh-board

Safe, repeatable steps for planning boards kept as **draft items in a GitHub Project (v2)**,
each with its own **ID** number field (GitHub gives drafts no number), a **Status** (Todo, In
Progress, Done) and an **Order** (1 = next). Several agent sessions can use one board: gh-board
takes each ID under a lock, writes through a fixed set of checks, and reads every write back.

Python 3 (standard library only), calling `gh api graphql` (gh does the login). Linux.

## The board rules it enforces

- Items are draft items; never converted, archived or deleted. Done items stay on the board.
  An item that is not needed is set Done with a line saying so (it keeps its ID).
- **ID**: set once when the item is added, = highest ID + 1 (gaps are never reused); never
  changed, except by `check` when two items share one (the newer gets the next free ID).
  Refer to items as "item N" (not "#N", which links issues in GitHub text).
- **Order**: only on Todo and In Progress items; cleared on Done; gaps are fine.
- **Owner**: an In Progress item's body starts with
  `Owner: session NAME (MACHINE, NOTE). Others read only.` Only that session writes the item
  (it says who it is with `--as NAME`); it removes the line when it sets Done or stops, or hands
  the item over. A stale Owner line is cleared by a person (`--override`, logged). Only line 1
  may start with `Owner:`: a body with such a line further down is never written (stripping
  line 1 would make it the owner). A CRLF line end (web page) is fine.
- A body is at most 65,000 characters (link a file for longer text); no control or bidi
  characters.
- **Notes**: `note` adds a dated block `Note DATE (session NAME):` and its text above the last
  `Links:` line (at the end if there is none); every byte of the body around it stays as it
  was (CRLF too). The same note twice from one session is written once.

## Safeguards (every command; not optional)

1. **Project check** on every answer from GitHub: gh is logged in as the config's owner; the
   board's owner (the config's `org`, else that user) is that kind and login, and so is the
   Project's own owner; and its Project N has the config's id, number and title, is **not public** (a public
   Project stops every command: `STOP: the Project is public; every draft is exposed`), and is
   **linked to the config's repo** on GitHub (so a config cannot bind a repo to another repo's
   board). Writes also need it open and updatable.
2. **Item check** before every write: the item (read fresh) belongs to the config's Project, is
   a draft item and is not archived. An item id is global, so a wrong one could reach another
   Project: it is refused (exit 3).
3. **Owner check**: a write to an item whose Owner line names another session is refused,
   unless `--as` is that session, or `--override` (logged).
4. **Repo scope**: a board is bound to one repo; gh-board works on the board of the git repo of
   the current folder. Another board is refused; `--override` lets a person use it only after a
   `y` typed on the terminal (logged). A session has no terminal, so it reads and writes only
   its own repo's board.
5. **Only four mutations exist in the code**: add a draft, set a field, clear a field, update a
   draft's body. Delete, archive and convert cannot be sent.
6. **Writes are sent once, never retried**, and read back: the result says exactly what landed.
   A write that got no answer (502, timeout) and does not show yet may still land: exit 4, not
   1. Once an `add` has landed, any later failure is exit 4 (a rerun would add it twice).
   Reads are retried on 502s, timeouts and rate limits (3 more tries).
7. **A lock per board** (flock, `~/.local/state/gh-board/<board>.lock`): writes on one machine
   queue. An **audit log** of every write and its result: `~/.local/state/gh-board/<board>.log`.
8. **Never list**: `~/.config/gh-board/never.json`, e.g. `[1, 2, "SomeOrg/3"]`: Projects no
   config or init may use (so no board may be named `never`). A plain number is a Project of
   the logged-in user, `"Owner/N"` Project N of that user or organization.
9. **gh gets an allowlist of environment variables** (home, path, locale, its login, keyring,
   proxy and certificates): no `GH_DEBUG`/`DEBUG`/`GODEBUG` (they print HTTP traffic), no
   `GH_HOST`. Requests go on stdin (`gh api graphql --input -`), never as `-f`/`-F` arguments.
10. **Text from GitHub is shown safely**: `list` and `show` print control, bidi and separator
    characters as `\xNN`/`\uNNNN`, so an escape sequence in a title cannot drive the terminal.
11. **Privacy scan before every write that sends text** (`add`, `edit`, `note`, `done
    --note-file`, `done --not-needed`, and an Owner-line `--note` of `add`, `status`, `owner`):
    a hit refuses the write, exit 1, nothing sent. It shows the rule and the place (line,
    column, length), never the text. See [Privacy scan](#privacy-scan).

## Install (per folder)

gh-board is a Claude Code plugin (the `gh-board` command, its skill, and a guard that refuses raw
Project writes). It is installed per project folder, never for every folder at once. Needs
`git`, `claude` and Python 3.8+ on the PATH.

1. **Dry run** (the default): `./install.sh /path/to/project` prints every step and changes
   nothing.
2. **Install**: `./install.sh --apply /path/to/project`. Inside git, the path must be the top
   of the main checkout.
3. **Load it**: run `/reload-plugins` in open Claude Code sessions in that folder (or start a new
   session). The same after `--upgrade`.
4. **Board config**: separate, made by `gh-board init` (see below). `--status` names the config
   bound to the folder's git origin.

What it writes: a read-only snapshot of this version at `.claude/gh-board/dist/<version>/`,
registered with Claude Code as that folder's own marketplace (local scope); a manifest
`.claude/gh-board/manifest.json`; gh-board's entries in `.claude/settings.local.json`; and
lines in the repo's local `.git/info/exclude` (never committed). Nothing else of the project.

The guard (a hook in sessions of that folder) refuses `gh api graphql`, GitHub GraphQL URLs,
`gh api` on projectsV2, and `gh project` except view, item-list and field-list **of this
folder's board** (its number, with `--owner @me` or the board's owner; `gh project list` shows
every board, so it is refused too). A session reads only its own board's config: a path into
`~/.config/gh-board` other than that one file (another board's config, `never.json`, the folder
itself, or a glob, variable or relative path after `cd` that may reach them) is refused, in Bash
and in Read, Grep and Glob. This folder's board is the one bound to the folder's repo, as
gh-board picks it; a folder without one reads none. The board
configs (`~/.config/gh-board`) and the install (`.claude/gh-board`) change only through
`gh-board init` and the installer: an edit tool or a non-reading command on them, or a redirect
into them, is refused. In a command that names them, so is a redirect whose target the guard
cannot tell (a variable, a glob, a relative path after `cd`); `2>&1` and `/dev/null` pass.
Heredoc text is checked by what reads it: a shell runs it (checked as commands), `cat` or `tee`
takes it as text. It stops accidents, not a session set on going around it.

If the guard itself fails (it exits with an error, times out, or finds no `python3`), Claude Code
blocks the call (`"onFailure": "block"` in its hook): Bash, Edit, Write, Read, Grep, Glob and MCP calls in that
session stop until the cause is fixed. A removed snapshot (after an uninstall, or a second upgrade
under a session still on the old one) blocks the same way. Then run `/reload-plugins` or start a
new session.

| command | what it does |
|---|---|
| `./install.sh --status DIR` | the install's state and the board bound to it; never writes (exit 0 healthy, 4 problems) |
| `./install.sh --upgrade [--apply] DIR` | move the folder to this source's version (the previous snapshot stays for running sessions) |
| `./install.sh --repair [--apply] DIR` | restore a damaged, moved or copied install, from a source at the same version |
| `./uninstall.sh [--apply] DIR` | remove what the installer added; files the project put in `.claude/gh-board/` stay |

A run that fails or is interrupted stops part-way (exit 3) and says so: rerun the same command to
finish it, or uninstall. A version's code never changes: after any change under `plugin/`, raise
`"version"` in `plugin/.claude-plugin/plugin.json` (the only version), then `--upgrade` each
folder. An upgrade with changed code under the same version is refused.

## Setting up a Project

Do this once per board, on the web, **before** `gh-board init`: the config records the Project's
title, so a rename after `init` stops every command (fix the `"title"` in the config if you
rename it).

1. **Create** a Project (your profile: Projects, New project, Table; for a team, the
   organization's Projects tab instead, see Organization boards). Keep it **private** (the
   default); gh-board stops on a public one.
2. **Name it** (the title at the top), e.g. after its repo.
3. **Fields** (Project menu `⋯`, Settings, Custom fields, New field):
   - `Status`: already there, single select with exactly `Todo`, `In Progress`, `Done`
     (rename or remove any other option);
   - `ID`: type **Number**;
   - `Order`: type **Number**.
   The names are exact (case too); `init` refuses a Project without exactly these three.
4. **Workflows** (Project menu `⋯`, Workflows): turn **off** `Item added to project`. It sets
   Status Todo on each new item and can race `add --status "In Progress"`. The others act only on
   issues and pull requests.
5. **Link the repo** (the repo's Projects tab, Link a project; or the Project's settings).
   **Needed**: `init` refuses a Project that is not linked to the folder's repo, and every
   command stops if the link goes. A Project can only be linked to a repo of the same owner.
6. **The view**, so each item's ID and Order show (the default view hides custom fields):
   - columns, left to right: **Title**, **ID**, **Order**, **Status** (`+` at the right end of
     the column headers adds a field; drag a header to move it). The number GitHub shows left of
     each row is only its place in the view, not its ID: Title first keeps the two apart. Hide
     the ones drafts do not use (Assignees, Linked pull requests, Sub-issues progress): a
     header's menu, Hide field;
   - **Group by Status** and **sort by Order** (the view menu, the arrow on the view's tab): each
     group lists the next item first; Done items have no Order and come last in their group;
   - **Save** (next to the view's tab): until then the change is yours only, and lost.
7. **Init**, from the repo's folder (it only reads GitHub; it writes the config after a `y`):
   ```
   gh-board init BOARD --number N
   gh-board check --dry-run
   ```
   On a Project that already has items, `check --dry-run` shows what breaks the rules (a missing
   or repeated ID, an Owner line that is not in the exact form, an Issue instead of a draft)
   before any session writes.

## Config (local only, never in a repo)

`~/.config/gh-board/<board>.json`, mode 600:

```json
{"owner": "Login", "number": 3, "title": "Project title", "repo": "Login/Repo",
 "project": "PVT_…",
 "status": {"field": "PVTSSF_…", "Todo": "…", "In Progress": "…", "Done": "…"},
 "order": "PVTF_…", "id": "PVTF_…"}
```

`gh-board init BOARD --number N` reads these ids from GitHub (it only reads), shows the file
and writes it only after a `y` typed on the terminal (not a pipe: a guard against accidents,
not against a session that fakes a terminal). It refuses a public Project, one on the
never list, an existing config, a Project not linked to the repo on GitHub, and a Project
without exactly: Status (single select: Todo, In
Progress, Done), ID (number), Order (number). `--print` only shows it; `--repo Owner/Name` if
the folder's origin is not the repo.

A person may add `"allow"`, for false alarms of the privacy scan: each entry lets one rule's
exact text through, and says why. The guard refuses sessions any edit of this folder:

```json
"allow": [{"rule": "private-name", "text": "Orion", "reason": "also the product's public name"}]
```

## Organization boards

A board can be an organization's Project, for a team: `gh-board init BOARD --number N --org ORG`
from a clone of the organization's repo. The config gets `"org": "ORG"`; `"owner"` stays your gh
login. Everything else is the same (drafts, ID, Status, Order, the same checks), with these
differences:

- Create it under the organization (its Projects tab), keep it private, and link it to a repo
  of the same organization (GitHub links a Project only to repos of its owner).
- Every member with access sees the drafts, their bodies and the Owner lines. So gh-board also
  scans its own lines there: the Owner line it writes (the machine is in it) and a note's header
  (the session name). A machine on a private-names list refuses the write; pass `--machine` a
  name the team may see.
- Teammates may add items on the web. An Issue or pull request is reported by `check` and never
  written; so is a Status option a workflow sets.
- The guard lets `gh project view/item-list/field-list` run only with `--owner ORG`.
- gh's token needs `read:org` and `project` (`gh auth refresh -s read:org,project`).

## Privacy scan

Before a write, gh-board scans the text the caller gives:
- the title, the body (a file or stdin), a note, a `--not-needed` reason and an Owner-line
  `--note`;
- for `edit`, only the lines that are new or changed against the body on the board.

It does not scan gh-board's own lines (the Owner line with its machine, a note header), nor text
already on GitHub. `--override` does not skip the scan.

- **Rules**: `plugin/privacy-rules`, shared with this repo's git hooks. They catch home paths,
  claude.ai session links and ids, UUIDs, emails, Tailscale names, addresses and keys, tokens
  and keys, webhooks, and board node ids (`PVT_…`, `PVTI_…`, `DI_…` of real length).
- **Private names**: each of these lists that exists, one name per line (`#` lines skipped).
  A name is matched in any case where no letter or digit touches it.
  - `~/.config/gh-board/private-names`
  - `~/.config/devproc/private-names`
  - `privacy-local` in the current repo's git folder

  A list must be a regular file of yours that no one else can write.
- **On a hit**: `privacy: refused, nothing sent`, then one line per hit, e.g.
  `body line 4, column 12 (21 characters): rule board-node-id`. Exit 1.
- **False alarm**: a person adds an `"allow"` entry to the board's config (see Config). No flag
  can skip the scan.
- **No pass by failure**: an unreadable rules file or list stops the write (exit 2).

## Commands

ITEM is `N`, `"item N"` or a `PVTI_…` id. Common options: `--board NAME` (default: the board
of this folder's repo), `--as NAME` (this session), `--override` (a person only, never a session).

| command | what it does |
|---|---|
| `list` | every item (archived ones too, marked), by Status, then Order: `item N  Status  Order  title` |
| `show ITEM` | title, Status, Order, `body-sha256`, body |
| `add --title T --body-file F [--status Todo\|"In Progress"] [--order N] [--machine M] [--note T]` | under the lock: next ID, add the draft, set ID/Status/Order, read back, then the ID part of check; prints `item N  PVTI_…`. In Progress needs `--as` and writes the Owner line. `--body-file -` reads stdin |
| `status ITEM Todo\|"In Progress"` | In Progress needs `--as` and writes the Owner line; Todo removes it (the owner stops). Done: use `done` |
| `order ITEM N` / `order ITEM --clear` | only Todo/In Progress items get an Order |
| `owner ITEM --set NAME` / `--hand-to NAME` / `--clear` | claim an ownerless In Progress item; the owner hands over or clears |
| `done ITEM [--not-needed REASON] [--note-file F]` | Status Done, Order cleared, Owner line removed, in one write; `--not-needed` puts `Not needed: REASON` first; `--note-file` (needs `--as`) also adds that note, as `note` does, in the same write |
| `note ITEM --body-file F [--since SHA]` | needs `--as`: add the note in F (`-` for stdin) above the `Links:` line, dated (UTC) and signed with the session; the rest of the body is kept byte for byte. Same owner rule as `edit`. Refused: an empty note, a line starting `Owner:` or `Links:` or looking like a note header, a body that would pass 65,000 characters (it says how many are left), and with `--since`, a body changed since `show`. The same note again prints `already there` and writes nothing, so a rerun after exit 4 is safe |
| `edit ITEM --body-file F --since SHA` | replace the body only if its sha256 is still SHA (from `show`); else refused and both shown. The Owner line cannot change through edit |
| `check [--dry-run]` | the board rules: duplicate ID (newer gets the next ID), missing ID (next ID, oldest first), Order on Done (cleared) are fixed; a gap, no Status, an Owner line on Done/Todo, a malformed Owner line, an archived or non-draft item, a broken ID or Order are reported. Notes (no effect on the exit): In Progress without owner, no `Links:` line |

## Exit codes

0 ok · 1 refused, problems found, or a write that surely did not happen · 2 usage or config
error · 3 safeguard stop · 4 a write whose outcome is unknown: run `gh-board check` first.

## Known limits

- The lock queues sessions on one machine. A session on another machine can take the same ID
  at the same moment; `add` runs the ID check right after and the newer item is renumbered
  (it prints the final number).
- GitHub has no conditional write: `edit --since` and `note` re-read the body just before
  writing, which leaves about a second in which another write can slip in.
- A token with the `project` scope reaches every Project of its user; the safeguards above stop
  mistakes, not a session that sets out to go around gh-board. Claude Code deny rules for raw
  `gh api graphql` and `gh project` commands help against accidents only (prefix matching).
- Items with over 50 field values, and Projects with over 50 fields, are refused, not guessed.
- GitHub's default workflow "Item added to project" sets Status Todo on each new item. In the
  live test it ran before `add` set In Progress (3 of 3 adds kept In Progress after 10 s); if it
  ever ran after, `check` shows it ("Todo but has an Owner line"). Turning that workflow off
  in the Project's settings removes the race.
- The config, never list, lock and log are found through `$HOME`.
- An organization's board has no "Ready for Review" state: the board rules are the same three
  Statuses.
- "Read only your own board" is enforced by the guard (text matching) and by `--override`
  asking a person; the gh token itself can read every Project of its user. A Grep or Glob over
  a folder above the configs (e.g. the home folder) is not refused.

## Tests

```
tests/gate.sh        everything below but the installer mutants; exit 0 only if all pass
tests/run.py         the tests, against tests/fake-gh (never GitHub); GHB_ONLY=REGEX for some
tests/mutate.py      each mutant in tests/mutants.txt weakens a safeguard; its test must fail
tests/privacy.sh     the privacy checker's own tests
tests/installer-e2e.sh        install.sh/uninstall.sh against the real claude CLI, in a sandbox
tests/installer-killsweep.sh  each install, upgrade and uninstall step killed (kill -9), then recovered
tests/installer-mutants.py    each mutant removes an installer safeguard; its e2e check must fail
```

The installer tests use a throwaway `CLAUDE_CONFIG_DIR` and `HOME`, hermetic git and no login: they
never touch the real `~/.claude` or `~/.config/gh-board`. `tests/installer-mutants.py` takes
about two hours (`-j 6` on 8 cores), so it is not in the gate: it must pass before a release
(`--changed` runs only the mutants on lines changed since the last tag).

The fake gh answers from a JSON board state (`state.json` next to the folder of its `gh` link)
and records anything gh-board must never do (another mutation, gh called another way, GH_DEBUG
or GH_HOST passed on); every test also checks that the other
Projects in the state were not touched. Each test runs with a temporary HOME and the real gh
logged out (empty GH_CONFIG_DIR), so a test cannot reach a real board.

## Privacy

`tools/privacy-check.sh` with `plugin/privacy-rules` (the rules gh-board's own scan uses) and the
local list `.git/privacy-local` (never committed) refuses commits and pushes that name a machine,
a user, a session, an email or a real Project/item id. Install the hooks once per clone:
`tools/install-hooks.sh` (again after a change to the checker or the rules).

## License

MIT: see `LICENSE`.
