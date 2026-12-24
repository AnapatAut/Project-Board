---
name: gh-board
description: Read or change this folder's planning board (a private GitHub Project of draft items with ID, Status and Order). Use before listing, adding, claiming, ordering, editing, noting on (posting or commenting on) or finishing a board item, or when a task names "item N".
---

# gh-board: this folder's planning board

The board is a private GitHub Project (v2) of **draft items**, bound to this folder's git repo.
Read and write it only with `gh-board` (on your PATH here; if not, use
`${CLAUDE_PLUGIN_ROOT}/bin/gh-board`). Never write it with raw `gh project` or `gh api graphql`:
the gh-board guard refuses them. Run gh-board from this repo's folder; elsewhere it stops.
Read only this folder's board: never another repo's board, its config, or `gh project list`
(the guard refuses them). Never use `--override`: it is for a person, never a session.
On an organization's board (its config has `"org"`) every team member sees what you write,
the Owner line too: if gh-board refuses your machine name, pass `--machine` a public name.

## Rules

- Items are drafts with an **ID** (a number gh-board sets; never changed, never reused),
  a **Status** (Todo, In Progress, Done) and an **Order** (1 = next; only on Todo and In
  Progress). Done items stay on the board. Nothing is deleted or archived; an item that is not
  needed is set Done with a reason.
- An In Progress item's body starts with
  `Owner: session NAME (MACHINE, NOTE). Others read only.` gh-board writes that line. Only that
  session writes the item; others only read it.
- A body ends with a `Links:` line (e.g. `Links: docs/X.md, <commit>`) and is at most 65,000
  characters.
- Refer to items as "item N", never "#N" (that links a GitHub issue).
- Before a write, gh-board scans your text for private things: machine and user names, session
  ids and links, emails, tokens, board node ids (`PVTI_…`). On a hit it refuses (exit 1,
  `privacy: refused, nothing sent`) and shows the rule and the line, never the text. Remove that
  text and run it again. Only a person can let a false alarm through (`"allow"` in the board's
  config); never edit the config or the lists yourself, and never reword a hit to slip past.
- `--as NAME` is your **exact** session name (the /rename name, e.g. `proj-1234`), never a short
  form: other sessions read the Owner line to know who owns an item.

## Commands

Options go after the command. Give `--as NAME` on every write.

```
gh-board list                                   # every item: ID, Status, Order, title
gh-board show N                                 # one item: its body and body-sha256
gh-board add --title T --body-file F [--status "In Progress" --as NAME] [--order N]
gh-board status N "In Progress" --as NAME       # claim it: writes the Owner line
gh-board status N Todo --as NAME                # stop working on it: Owner line removed
gh-board order N 2 --as NAME                    # or: order N --clear
gh-board owner N --hand-to OTHER --as NAME      # or: --clear, or --set NAME on an ownerless item
gh-board done N --as NAME [--not-needed REASON] # Done, Order cleared, Owner line removed
gh-board done N --note-file F --as NAME         # the same, and the close note, in one write
gh-board note N --body-file F --as NAME         # dated note above Links:; the rest stays as is
gh-board edit N --body-file F --since SHA --as NAME   # SHA from show; refused if it changed
gh-board check --dry-run                        # the board rules; `check` without --dry-run
                                                # fixes IDs and Order: ask the person first
```

To post, comment or leave a note on an item, use `note` (never `edit` to append): it keeps the
body byte for byte and writes a repeat once. A note may not have a line starting `Owner:` or
`Links:`. `--body-file -` reads stdin. Before your first write in a session, run `gh-board check
--dry-run` and `gh-board list`, and report anything unexpected.

## Exit codes

- 0 ok.
- 1 refused, problems found (check), or a write that surely did not happen.
- 2 usage or config error.
- 3 safeguard stop (wrong repo, Project or item): stop and tell the person.
- 4 outcome unknown: run `gh-board check` and `gh-board show N` before anything else; never
  rerun an `add` blindly (it would add the item twice). A `note` rerun is safe: a note already
  there is not written again.
