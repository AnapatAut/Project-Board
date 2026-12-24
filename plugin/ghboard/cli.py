"""Command line of gh-board. See README.md."""

import argparse
import os
import sys
import traceback

from . import config, ops
from .board import Board
from .errors import BoardError, UsageError
from .init import cmd_init

PLUGIN_JSON = (".claude-plugin", "plugin.json")   # the version lives there, once


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def _positive(s):
    try:
        n = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {s!r}")
    if n < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return n


def parser():
    common = _Parser(add_help=False)
    common.add_argument("--board", "-b", metavar="NAME",
                        help="the board (default: the one bound to this folder's repo)")
    common.add_argument("--as", dest="as_name", metavar="NAME",
                        help="this session's name, for the Owner check")
    common.add_argument("--override", action="store_true",
                        help="a person only, never a session: pass the owner check and the repo "
                             "scope (another repo's board: asks y on the terminal) (logged)")

    p = _Parser(prog="gh-board", description="Safe steps for planning boards (GitHub Projects).")
    p.add_argument("--version", action="store_true", help="print the version")
    sub = p.add_subparsers(dest="cmd", parser_class=_Parser)

    s = sub.add_parser("init", help="read a Project's ids and write its config (asks y on the terminal)")
    s.add_argument("board")
    s.add_argument("--number", type=_positive, required=True)
    s.add_argument("--repo", help="Owner/Name (default: this folder's origin)")
    s.add_argument("--org", help="the organization that owns the Project (default: your own Projects)")
    s.add_argument("--print", dest="print_only", action="store_true", help="only show it")

    sub.add_parser("list", parents=[common], help="items by Status, then Order")
    s = sub.add_parser("show", parents=[common], help="one item, its body and body-sha256")
    s.add_argument("item")

    s = sub.add_parser("add", parents=[common], help="add a draft item with the next ID")
    s.add_argument("--title", required=True)
    s.add_argument("--body-file", required=True, help="a file, or - for stdin")
    s.add_argument("--status", default="Todo", choices=["Todo", "In Progress"])
    s.add_argument("--order", type=_positive)
    s.add_argument("--machine", help="for the Owner line (default: this host)")
    s.add_argument("--note", help="for the Owner line, after the machine")

    s = sub.add_parser("status", parents=[common], help="set Todo or In Progress")
    s.add_argument("item")
    s.add_argument("status", choices=["Todo", "In Progress", "Done"])
    s.add_argument("--machine")
    s.add_argument("--note")

    s = sub.add_parser("order", parents=[common], help="set or clear Order")
    s.add_argument("item")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("order", nargs="?", type=_positive)
    g.add_argument("--clear", action="store_true")

    s = sub.add_parser("owner", parents=[common], help="set, hand over or clear the Owner line")
    s.add_argument("item")
    s.add_argument("--set", dest="set_name", metavar="NAME")
    s.add_argument("--hand-to", metavar="NAME")
    s.add_argument("--clear", action="store_true")
    s.add_argument("--machine")
    s.add_argument("--note")

    s = sub.add_parser("done", parents=[common], help="Done, Order cleared, Owner line removed")
    s.add_argument("item")
    s.add_argument("--not-needed", metavar="REASON")
    s.add_argument("--note-file", metavar="F",
                   help="also add this note (a file, or - for stdin), in the same write; needs --as")

    s = sub.add_parser("note", parents=[common],
                       help="add a dated note above the Links: line; the rest of the body stays")
    s.add_argument("item")
    s.add_argument("--body-file", required=True, help="a file, or - for stdin")
    s.add_argument("--since", metavar="SHA256",
                   help="refused unless the body still has this body-sha256 (from show)")

    s = sub.add_parser("edit", parents=[common], help="replace a body, only if unchanged since read")
    s.add_argument("item")
    s.add_argument("--body-file", required=True)
    s.add_argument("--since", required=True, metavar="SHA256")

    s = sub.add_parser("check", parents=[common], help="check the board rules; fix what is safe")
    s.add_argument("--dry-run", action="store_true")
    return p


def run(argv):
    a = parser().parse_args(argv)
    if a.version:
        import json
        from pathlib import Path
        print(json.loads((Path(__file__).resolve().parent.parent.joinpath(*PLUGIN_JSON))
                         .read_text())["version"])
        return 0
    if a.cmd is None:
        raise UsageError("give a command: init, list, show, add, status, order, owner, done, note, edit, check")
    if a.cmd == "init":
        return cmd_init(a.board, a.number, a.repo, a.print_only, a.org)
    name, cfg, scope_note = config.pick(a.board, a.override)
    ctx = ops.Ctx(Board(name, cfg), a.as_name, a.override)
    if scope_note:
        ctx.used_override(scope_note)
    if a.cmd == "list":
        return ops.cmd_list(ctx)
    if a.cmd == "show":
        return ops.cmd_show(ctx, a.item)
    if a.cmd == "add":
        return ops.cmd_add(ctx, a.title, a.body_file, a.status, a.order, a.machine, a.note)
    if a.cmd == "status":
        return ops.cmd_status(ctx, a.item, a.status, a.machine, a.note)
    if a.cmd == "order":
        return ops.cmd_order(ctx, a.item, None if a.clear else a.order)
    if a.cmd == "owner":
        return ops.cmd_owner(ctx, a.item, a.set_name, a.clear, a.hand_to, a.machine, a.note)
    if a.cmd == "done":
        return ops.cmd_done(ctx, a.item, a.not_needed, a.note_file)
    if a.cmd == "note":
        return ops.cmd_note(ctx, a.item, a.body_file, a.since)
    if a.cmd == "edit":
        return ops.cmd_edit(ctx, a.item, a.body_file, a.since)
    if a.cmd == "check":
        return ops.cmd_check(ctx, a.dry_run)
    raise UsageError(f"unknown command {a.cmd}")


def main(argv=None):
    try:
        return run(sys.argv[1:] if argv is None else argv)
    except BoardError as e:
        print(f"gh-board: {e.message}", file=sys.stderr)
        if e.details:
            for line in str(e.details).rstrip("\n").split("\n"):
                print(f"  {line}", file=sys.stderr)
        return e.code
    except BrokenPipeError:
        # The reader went away (e.g. `gh-board list | head -1`): stop quietly, 141 like SIGPIPE.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except OSError:
            pass
        if ops.WRITE_SENT:
            print("gh-board: output cut off after a write: run gh-board show/check to see it",
                  file=sys.stderr)
        return 141
    except KeyboardInterrupt:
        if ops.WRITE_SENT:
            print("gh-board: stopped after a write was sent: outcome unknown: run gh-board check",
                  file=sys.stderr)
            return 4
        print("gh-board: stopped", file=sys.stderr)
        return 130
    except Exception:
        print("gh-board: unexpected error:", file=sys.stderr)
        traceback.print_exc(limit=5)
        if ops.WRITE_SENT:
            print("gh-board: a write was sent: outcome unknown: run gh-board check", file=sys.stderr)
            return 4
        return 2
