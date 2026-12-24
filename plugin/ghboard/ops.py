"""The commands. Every change to an item goes through guarded_write():

  fresh item (project check + item check) -> owner check -> audit -> one write -> read back.

A write is sent once and never retried: after any error the item is read back, and the
result says exactly what landed. Writes to a board run under its lock (lock.BoardLock).
"""

import datetime
import difflib
import socket
import sys

from . import gh, privacy, rules
from .board import Board
from .errors import BoardError, GhError, Refused, UsageError, WriteUnknown
from .lock import BoardLock, audit

STATUSES = ("Todo", "In Progress", "Done")

# Set once a write has been sent: an unexpected stop after it must say "outcome unknown".
WRITE_SENT = False


def out(line=""):
    print(line, flush=True)


def warn(line):
    print(f"gh-board: {line}", file=sys.stderr, flush=True)


class Ctx:
    """What every command needs: the board, who this session is, the override."""

    def __init__(self, board, as_name=None, override=False):
        self.board = board
        self.cfg = board.cfg
        if as_name is not None and not rules.NAME.match(as_name):
            raise UsageError(f"bad --as name {as_name!r}")
        self.as_name = as_name
        self.override = override

    def audit(self, event, **f):
        audit(self.board.name, event, session=self.as_name, **f)

    def used_override(self, what):
        warn(f"--override used: {what} (logged)")
        self.audit("override", what=what)


# -- the one write path ------------------------------------------------------------------

def owner_check(ctx, it, purpose):
    """Refuse a write to an item whose Owner line names another session."""
    state, name = rules.owner_of(it.body or "")
    if state == "none":
        return
    if state == "ok" and ctx.as_name == name:
        return
    who = f"session {name}" if state == "ok" else "a malformed Owner line"
    if ctx.override:
        ctx.used_override(f"owner check on {label(it)} ({who}) for {purpose}")
        return
    hint = f" (give --as {name} if this session is it)" if state == "ok" else ""
    raise Refused(f"{label(it)} is owned by {who}: others read only{hint}")


def label(it):
    return f"item {it.num}" if it.num is not None else it.pvti


def guarded_write(ctx, it, changes, purpose, id_from=None, skip_owner_check=False,
                  exact_body=False):
    """Write changes to item `it` (fresh from board.read_item(for_write=True)).

    changes: any of body (str), status (name), order (int, or None to clear), id (int).
    id: allowed only with id_from equal to the item's current ID value (None: it has none; a
    number: a duplicate check renumbers). exact_body: the body is sent as it is (CRLF kept)
    instead of normalized. Returns the item as read back.
    """
    global WRITE_SENT
    cfg, b = ctx.cfg, ctx.board
    if it.project_id != cfg["project"] or it.type != "DRAFT_ISSUE" or it.archived or not it.draft_id:
        raise BoardError("internal: guarded_write needs an item that passed the item check")
    if not skip_owner_check:
        owner_check(ctx, it, purpose)
    unknown = set(changes) - {"body", "status", "order", "id"}
    if unknown or not changes:
        raise BoardError(f"internal: bad changes {sorted(unknown)}")
    if "id" in changes:
        if "id" not in (id_from or ()) or it.id_raw != id_from["id"]:
            raise BoardError(f"internal: refused to change the ID of {label(it)} "
                             f"(it is {it.id_raw!r})")
        if type(changes["id"]) is not int or changes["id"] < 1:
            raise BoardError("internal: an ID is a whole number >= 1")

    muts = []
    pid, iid = cfg["project"], it.pvti
    if "body" in changes:
        try:
            body = (rules.check_body_exact if exact_body else rules.check_body)(changes["body"])
        except ValueError as e:
            raise Refused(f"{label(it)}: not written: the new body {e} (its text on GitHub may "
                          "have it: fix it with gh-board edit or in the web page)")
        if rules.later_owner_lines(body):
            raise Refused(f"{label(it)}: not written: the body has an Owner: line after the "
                          "first line (only line 1 may be one): remove it")
        if rules.owner_of(body)[0] == "bad":
            raise Refused(f"{label(it)}: not written: the new first line starts with Owner: "
                          "but is not an Owner line")
        changes = dict(changes, body=body)
        muts.append(("updateProjectV2DraftIssue", {"draftIssueId": it.draft_id, "body": body}))
    if "status" in changes:
        if changes["status"] not in STATUSES:
            raise BoardError(f"internal: bad status {changes['status']!r}")
        muts.append(("updateProjectV2ItemFieldValue", {
            "projectId": pid, "itemId": iid, "fieldId": cfg["status"]["field"],
            "value": {"singleSelectOptionId": cfg["status"][changes["status"]]}}))
    if "order" in changes:
        o = changes["order"]
        if o is None:
            muts.append(("clearProjectV2ItemFieldValue",
                         {"projectId": pid, "itemId": iid, "fieldId": cfg["order"]}))
        else:
            if type(o) is not int or o < 1:
                raise BoardError("internal: an Order is a whole number >= 1")
            muts.append(("updateProjectV2ItemFieldValue", {
                "projectId": pid, "itemId": iid, "fieldId": cfg["order"], "value": {"number": o}}))
    if "id" in changes:
        muts.append(("updateProjectV2ItemFieldValue", {
            "projectId": pid, "itemId": iid, "fieldId": cfg["id"],
            "value": {"number": changes["id"]}}))

    before = {"status": b.status_of(it), "order": it.order_raw, "id": it.id_raw,
              "body_sha": rules.sha(it.body or "")}
    want = {k: v for k, v in changes.items() if k != "body"}
    if "body" in changes:
        want["body_sha"] = rules.sha(changes["body"])
    ctx.audit("write", item=it.pvti, purpose=purpose, before=before, want=want)

    error, transient = None, False
    WRITE_SENT = True
    try:
        gh.write(muts)
    except GhError as e:
        error, transient = e.message, e.transient
    try:
        now = b.read_item(it.pvti)
    except (GhError, BoardError) as e:
        _audit_after(ctx, "result", item=it.pvti, outcome="unknown", error=error, readback=str(e))
        raise WriteUnknown(f"{label(it)}: the write {'failed' if error else 'was sent'} and "
                           f"reading it back failed: outcome unknown: run gh-board check",
                           f"write: {error or 'ok'}\nread back: {e}")
    got = {"status": b.status_of(now), "order": now.order_raw, "id": now.id_raw,
           "body_sha": rules.sha(now.body or "")}
    landed = [k for k in want if _same(got[k], want[k])]
    missing = [k for k in want if k not in landed]
    _audit_after(ctx, "result", item=it.pvti, error=error, got=got,
                 outcome="ok" if not missing else ("none" if not landed else "partial"))
    if not missing:
        if error:
            warn(f"{label(it)}: GitHub reported an error ({error}) but the read back shows "
                 "every change in place")
        return now
    unchanged = all(_same(got[k], before[k]) for k in want)
    detail = "\n".join(f"{k}: wanted {want[k]!r}, is {got[k]!r}" for k in missing)
    if error and unchanged and not transient:
        raise Refused(f"{label(it)}: the write failed and nothing changed: {error}", detail)
    if error and unchanged:
        # A 502 or a timeout: GitHub may still apply it after this read.
        raise WriteUnknown(f"{label(it)}: the write got no answer ({error}) and nothing shows "
                           "yet: it may still land: run gh-board show/check in a minute "
                           "before trying again", detail)
    raise WriteUnknown(f"{label(it)}: only part of the write is in place "
                       f"({', '.join(landed) or 'none'} of {', '.join(want)}): "
                       "run the command again or gh-board check",
                       (f"error: {error}\n" if error else "") + detail)


def _audit_after(ctx, event, **f):
    """Audit after a write was sent: a log that fails then must not hide what happened."""
    try:
        ctx.audit(event, **f)
    except BoardError as e:
        warn(f"could not write the audit log: {e.message}")


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return float(a) == float(b)
    return a == b


# -- reading ------------------------------------------------------------------------------

def _status_rank(s):
    return {"In Progress": 0, "Todo": 1, "Done": 2}.get(s, 3)


def cmd_list(ctx):
    b = ctx.board
    items = b.read_all()
    def key(i):
        s = b.status_of(i)
        o = rules.int_value(i.order_raw)
        return (_status_rank(s), o is None, o or 0, i.num is None, i.num or 0, i.created_at)
    for i in sorted(items, key=key):
        s = b.status_of(i) or "-"
        o = f"{i.order_raw:g}" if i.order_raw is not None else "-"
        n = f"item {i.num}" if i.num is not None else i.pvti
        t = rules.shown(i.title, False) if i.title is not None else f"({i.type})"
        flags = " [archived]" if i.archived else ""
        out(f"{n:<10} {s:<11} {o:>5}  {t}{flags}")
    return 0


def cmd_show(ctx, ref):
    b = ctx.board
    it = b.read_item(b.resolve(ref))
    out(f"{label(it)}  {it.pvti}")
    out(f"title:  {rules.shown(it.title or '', False)}")
    out(f"status: {b.status_of(it) or '-'}   order: "
        f"{f'{it.order_raw:g}' if it.order_raw is not None else '-'}")
    out(f"body-sha256: {rules.sha(it.body or '')}")
    out("-----")
    out(rules.shown(it.body or "", True))
    return 0


# -- writing ------------------------------------------------------------------------------

def _machine(machine):
    return machine or socket.gethostname().split(".")[0]


def _owner_line(ctx, name, machine, note):
    """The Owner line gh-board will write (UsageError if malformed). On an organization's board
    every member sees it: it is scanned like the caller's text (a private machine refuses)."""
    try:
        line = rules.owner_line(name, _machine(machine), note)
    except ValueError as e:
        raise UsageError(str(e))
    if ctx.cfg.get("org"):
        privacy.check(ctx, [("Owner line", privacy.one_line(line))], hint=privacy.OWN_HINT)
    return line


def _read_body_file(path):
    try:
        if path == "-":
            raw = sys.stdin.buffer.read(1_000_000)
        else:
            with open(path, "rb") as f:
                raw = f.read(1_000_000)
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise UsageError(f"cannot read body file {path}: {e}")
    try:
        return rules.check_body(text)
    except ValueError as e:
        raise UsageError(str(e))


def _fresh(ctx, ref, items=None):
    """The item, fresh; if asked for by number, it must still have that number."""
    from .board import parse_ref
    it = ctx.board.read_item(ctx.board.resolve(ref, items), for_write=True)
    kind, val = parse_ref(ref)
    if kind == "num" and it.num != val:
        raise Refused(f"item {val} ({it.pvti}) has ID {it.id_raw!r} now: it changed meanwhile: "
                      "list again")
    return it


def cmd_add(ctx, title, body_file, status, order, machine, note):
    b = ctx.board
    try:
        title = rules.check_title(title)
    except ValueError as e:
        raise UsageError(str(e))
    body = _read_body_file(body_file)
    if rules.owner_of(body)[0] != "none" or rules.later_owner_lines(body):
        raise UsageError("the body must have no Owner: line: for an In Progress item use "
                         "--status 'In Progress' --as NAME and gh-board writes it")
    privacy.check(ctx, [("title", privacy.one_line(title)), ("body", body),
                        ("--note", privacy.one_line(note))])
    if status not in ("Todo", "In Progress"):
        raise UsageError("a new item is Todo or In Progress")
    if status == "In Progress":
        if not ctx.as_name:
            raise UsageError("an In Progress item needs its owner: give --as NAME")
        body = rules.with_owner(body, _owner_line(ctx, ctx.as_name, machine, note))
    try:
        body = rules.check_body(body)
    except ValueError as e:
        raise UsageError(str(e))
    if order is not None and order < 1:
        raise UsageError("--order is a whole number >= 1")

    global WRITE_SENT
    with BoardLock(b.name):
        items = b.read_all(for_write=True)
        before = {i.pvti for i in items}
        nid = rules.next_id(items)
        ctx.audit("add", title=title, body_sha=rules.sha(body), next_id=nid)
        pvti, error, transient = None, None, False
        WRITE_SENT = True
        try:
            d = gh.write([("addProjectV2DraftIssue",
                           {"projectId": ctx.cfg["project"], "title": title, "body": body})])
            pvti = ((d.get("m0") or {}).get("projectItem") or {}).get("id")
            if not isinstance(pvti, str) or not pvti.startswith("PVTI_"):
                error, pvti, transient = "no item id in GitHub's answer", None, True
        except GhError as e:
            error, transient = e.message, e.transient
        if pvti is None:
            pvti = _find_added(ctx, before, title, body, error, transient)
        try:
            final = _finish_add(ctx, pvti, title, body, nid, status, order, error)
        except WriteUnknown:
            raise
        except BoardError as e:
            raise WriteUnknown(f"{pvti} was added, then: {e.message}: run gh-board check "
                               "(do not add it again)", e.details)
    out(f"item {final.num}  {final.pvti}")
    return 0


def _finish_add(ctx, pvti, title, body, nid, status, order, error):
    """After the draft is on the board: its ID, Status, Order; then the ID part of check."""
    b = ctx.board
    _audit_after(ctx, "added", item=pvti, error=error)
    it = b.read_item(pvti, for_write=True)
    if it.title != title or rules.sha(it.body or "") != rules.sha(body):
        raise WriteUnknown(f"{pvti}: the added item does not read back with the title and "
                           "body sent: check it by hand (gh-board show)")
    changes = {"id": nid, "status": status}
    if order is not None:
        changes["order"] = order
    try:
        guarded_write(ctx, it, changes, "add", id_from={"id": None})
    except (Refused, WriteUnknown) as e:
        raise WriteUnknown(f"{pvti} was added but setting its ID/Status/Order did not "
                           "fully land: run gh-board check", f"{e.message}\n{e.details or ''}")
    # Another machine may have taken the same ID: the ID part of check, now.
    items = b.read_all(for_write=True)
    fixes, _, _ = rules.plan_check(items, b.status_names)
    for f in fixes:
        if f[0] == "id":
            p = _apply_fix(ctx, f)
            if p:
                warn(p)
    return b.read_item(pvti)


def _find_added(ctx, before, title, body, error, transient):
    """After an add that failed or gave no id: the one new draft with this title and body."""
    try:
        items = ctx.board.read_all(for_write=True)
    except (GhError, BoardError) as e:
        raise WriteUnknown(f"the add failed ({error}) and the board could not be read: "
                           "outcome unknown: run gh-board check before adding again", str(e))
    new = [i for i in items if i.pvti not in before and i.title == title and i.body == body
           and i.id_raw is None]
    if len(new) == 1:
        warn(f"the add reported an error ({error}) but the item is on the board: using it")
        return new[0].pvti
    if not new:
        _audit_after(ctx, "add-failed", error=error, transient=transient)
        if transient:
            raise WriteUnknown(f"the add got no answer ({error}) and the item is not on the "
                               "board yet: it may still land: run gh-board list in a minute "
                               "before adding again")
        raise Refused(f"the add was refused and the board has no new item: nothing added ({error})")
    raise WriteUnknown(f"the add failed ({error}) and {len(new)} new items match: "
                       "run gh-board check, then set Done the extra one",
                       "\n".join(i.pvti for i in new))


def _apply_fix(ctx, fix):
    """One fix of check, on a fresh read; skipped (as a problem) if the item changed meanwhile."""
    b = ctx.board
    kind, it = fix[0], fix[1]
    now = b.read_item(it.pvti, for_write=True)
    if kind == "id":
        if now.id_raw != it.id_raw:
            return f"{it.pvti}: its ID changed while check ran: run check again"
        guarded_write(ctx, now, {"id": fix[2]}, "check: " + fix[3], id_from={"id": it.id_raw},
                      skip_owner_check=True)
        out(f"fixed: {fix[3]}")
    elif kind == "clear_order":
        if b.status_of(now) != "Done" or now.order_raw is None:
            return f"{it.pvti}: changed while check ran: run check again"
        guarded_write(ctx, now, {"order": None}, "check: " + fix[2], skip_owner_check=True)
        out(f"fixed: {fix[2]}")
    return None


def cmd_status(ctx, ref, status, machine, note):
    if status == "Done":
        raise UsageError("to set an item Done use: gh-board done ITEM (it also clears Order "
                         "and the Owner line)")
    if status not in STATUSES:
        raise UsageError(f"status is one of: {', '.join(STATUSES)}")
    privacy.check(ctx, [("--note", privacy.one_line(note))])
    line = None
    if status == "In Progress":
        if not ctx.as_name:
            raise UsageError("In Progress needs its owner: give --as NAME")
        line = _owner_line(ctx, ctx.as_name, machine, note)   # checked before any read
    b = ctx.board
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        state, name = rules.owner_of(it.body or "")
        changes = {}
        if status == "In Progress":
            if not (state == "ok" and name == ctx.as_name):
                changes["body"] = rules.with_owner(it.body or "", line)
        elif state != "none":   # Todo: the owner stops
            changes["body"] = rules.strip_owner(it.body)
        if b.status_of(it) != status:
            changes["status"] = status
        if not changes:
            out(f"{label(it)}: already {status}: nothing to change")
            return 0
        now = guarded_write(ctx, it, changes, f"status {status}")
    out(f"{label(now)}: {status}")
    return 0


def cmd_order(ctx, ref, order):
    b = ctx.board
    if order is not None and order < 1:
        raise UsageError("Order is a whole number >= 1 (or --clear)")
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        if order is not None and b.status_of(it) not in ("Todo", "In Progress"):
            raise Refused(f"{label(it)} is {b.status_of(it) or 'without Status'}: "
                          "Order is only on Todo and In Progress items")
        if _same(it.order_raw, order) or (order is None and it.order_raw is None):
            out(f"{label(it)}: Order already {order if order is not None else 'empty'}")
            return 0
        now = guarded_write(ctx, it, {"order": order}, f"order {order}")
    out(f"{label(now)}: Order {order if order is not None else 'cleared'}")
    return 0


def cmd_owner(ctx, ref, set_name, clear, hand_to, machine, note):
    b = ctx.board
    if sum(x is not None and x is not False for x in (set_name, clear or None, hand_to)) != 1:
        raise UsageError("give exactly one of --set NAME, --clear, --hand-to NAME")
    for n in (set_name, hand_to):
        if n is not None and not rules.NAME.match(n):
            raise UsageError(f"bad session name {n!r}")
    privacy.check(ctx, [("--note", privacy.one_line(note))])
    to = set_name if set_name is not None else hand_to
    line = _owner_line(ctx, to, machine, note) if to is not None else None   # before any read
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        state, name = rules.owner_of(it.body or "")
        if set_name is not None:
            if b.status_of(it) != "In Progress":
                raise Refused(f"{label(it)} is not In Progress: use gh-board status ITEM "
                              f"'In Progress' --as {set_name}")
            if state == "ok" and name == set_name:
                out(f"{label(it)}: already owned by session {set_name}")
                return 0
            if state != "none" and not ctx.override:
                raise Refused(f"{label(it)} already has an owner "
                              f"({'session ' + name if name else 'malformed line'}): "
                              "its owner hands it over (--hand-to), or a person clears it (--override)")
            if ctx.as_name is None:
                ctx.as_name = set_name
            elif ctx.as_name != set_name:
                raise UsageError("--set NAME must be this session (--as)")
            new_owner = set_name
        elif hand_to is not None:
            if state != "ok":
                raise Refused(f"{label(it)} has no owner to hand over")
            new_owner = hand_to
        else:
            if state == "none":
                out(f"{label(it)}: has no Owner line")
                return 0
            new_owner = None
        if new_owner is None:
            body = rules.strip_owner(it.body)
        else:
            body = rules.with_owner(it.body or "", line)
        now = guarded_write(ctx, it, {"body": body}, "owner " + (new_owner or "clear"))
    out(f"{label(now)}: " + (f"owner session {new_owner}" if new_owner else "Owner line removed"))
    return 0


def _today():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")


def _read_note(ctx, path):
    """The note text from a file (or - for stdin), checked; nothing is read from GitHub yet."""
    if not ctx.as_name:
        raise UsageError("a note needs --as NAME (your exact session name): it is signed with it")
    text = _read_body_file(path)
    try:
        note = rules.check_note(text)
    except ValueError as e:
        raise Refused(f"note not written: {e}")
    privacy.check(ctx, [("note", text)])
    if ctx.cfg.get("org"):   # the team sees the note's header (with this session's name) too
        privacy.check(ctx, [("note header", privacy.one_line(f"Note {_today()} (session "
                                                              f"{ctx.as_name}):"))],
                      hint=privacy.OWN_HINT)
    return note


def _add_note(it, body, ctx, note, date):
    """`body` with the note in it, or None if this session's same note is already there."""
    if rules.note_present(body, ctx.as_name, note):
        return None
    new = rules.with_note(body, ctx.as_name, date, note)
    if len(new) > rules.MAX_BODY:
        room = rules.MAX_BODY - (len(new) - len(note))
        raise Refused(f"{label(it)}: note not written: the body would be {len(new)} characters, "
                      f"over {rules.MAX_BODY}: {max(room, 0)} characters are left for the note "
                      f"(it has {len(note)}): link a file instead")
    return new


def cmd_note(ctx, ref, body_file, since=None):
    b = ctx.board
    if since is not None:
        _check_since(since)
    note = _read_note(ctx, body_file)
    date = _today()
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        owner_check(ctx, it, "note")
        if since is not None and rules.sha(it.body or "") != since:
            raise Refused(f"{label(it)}: the body changed since you read it (its body-sha256 is "
                          f"not --since): nothing written. Read it again (gh-board show)")
        new = _add_note(it, it.body or "", ctx, note, date)
        if new is None:
            out(f"{label(it)}: already there: this note of session {ctx.as_name} (nothing written)")
            return 0
        now = guarded_write(ctx, it, {"body": new}, "note", skip_owner_check=True,
                            exact_body=True)
    out(f"{label(now)}: note added (body-sha256 {rules.sha(now.body or '')})")
    return 0


def cmd_done(ctx, ref, not_needed, note_file=None):
    b = ctx.board
    if not_needed is not None:
        try:
            not_needed = rules.clean_text(not_needed, "--not-needed", multiline=False).strip()
        except ValueError as e:
            raise UsageError(str(e))
        if not not_needed or len(not_needed) > 500:
            raise UsageError("--not-needed needs a reason of 1 to 500 characters")
        privacy.check(ctx, [("--not-needed", privacy.one_line(not_needed))])
    note = _read_note(ctx, note_file) if note_file is not None else None
    date = _today()
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        cur = it.body or ""
        body = rules.strip_owner(cur)
        if not_needed is not None:
            line = f"Not needed: {not_needed}"
            if rules.first_line(body).rstrip("\r") != line:
                sep = rules.eol_of(cur) if note is not None else "\n"
                body = line + sep + sep + body
        noted = False
        if note is not None:
            owner_check(ctx, it, "done")
            with_it = _add_note(it, body, ctx, note, date)
            if with_it is not None:
                body, noted = with_it, True
        changes = {}
        if body != cur:
            changes["body"] = body
        if b.status_of(it) != "Done":
            changes["status"] = "Done"
        if it.order_raw is not None:
            changes["order"] = None
        if not changes:
            out(f"{label(it)}: already Done" + (" (the note is already there)" if note else ""))
            return 0
        now = guarded_write(ctx, it, changes, "done", skip_owner_check=note is not None,
                            exact_body=note is not None)
    out(f"{label(now)}: Done" + (", note added" if noted else ""))
    return 0


def _check_since(since):
    if not isinstance(since, str) or len(since) != 64 or any(c not in "0123456789abcdef" for c in since):
        raise UsageError("--since is the body-sha256 that gh-board show printed (64 hex)")


def cmd_edit(ctx, ref, body_file, since):
    b = ctx.board
    _check_since(since)
    new = _read_body_file(body_file)
    with BoardLock(b.name):
        it = _fresh(ctx, ref)
        cur = it.body or ""
        if rules.sha(cur) != since:
            diff = "".join(difflib.unified_diff(cur.splitlines(True), new.splitlines(True),
                                                "body now on the board", "your new body"))
            raise Refused(f"{label(it)}: the body changed since you read it: nothing written. "
                          "Read it again (gh-board show) and redo your change", diff or None)
        if rules.owner_of(cur)[0] != "none" or rules.owner_of(new)[0] != "none":
            if rules.first_line(cur).rstrip("\r") != rules.first_line(new):
                raise Refused("the Owner line changes only through gh-board owner/status/done: "
                              "keep the first line as it is")
        if new == cur:
            out(f"{label(it)}: body unchanged")
            return 0
        privacy.check(ctx, [("body", privacy.new_lines(cur, new))])
        now = guarded_write(ctx, it, {"body": new}, "edit")
    out(f"{label(now)}: body replaced (body-sha256 {rules.sha(now.body or '')})")
    return 0


def cmd_check(ctx, dry_run):
    b = ctx.board

    def run():
        items = b.read_all(for_write=not dry_run)
        fixes, problems, notes = rules.plan_check(items, b.status_names)
        for n in notes:
            out(f"note: {n}")
        later = []
        for f in fixes:
            text = f[3] if f[0] == "id" else f[2]
            if dry_run:
                out(f"would fix: {text}")
            else:
                p = _apply_fix(ctx, f)
                if p:
                    later.append(p)
        for p in problems + later:
            out(f"problem: {p}")
        bad = problems or later or (dry_run and fixes)
        done = len(fixes) - len(later)
        out(f"check: {len(items)} items, {done} {'to fix' if dry_run else 'fixed'}, "
            f"{len(problems) + len(later)} problems, {len(notes)} notes")
        return 1 if bad else 0

    if dry_run:
        return run()
    with BoardLock(b.name):
        return run()
