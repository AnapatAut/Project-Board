"""The board rules as pure functions (no GitHub calls): Owner lines, bodies, IDs, findings."""

import hashlib
import math
import re
import unicodedata

MAX_BODY = 65000
MAX_TITLE = 256
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_OWNER = re.compile(r"^Owner: session ([A-Za-z0-9][A-Za-z0-9._-]{0,63}) \((.+)\)\. Others read only\.$")
_NOTE_BAD = re.compile(r"[()\n\r]")
# Line/paragraph separators and bidi controls (text that reads differently than it is).
_BIDI_AND_SEPARATORS = set("\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c")


def sha(body):
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def first_line(body):
    return body.split("\n", 1)[0]


def owner_of(body):
    """(state, name): ("none", None) | ("ok", name) | ("bad", None) for a malformed Owner line.

    A body edited in the web page may end lines with CRLF: the CR is not part of the line.
    """
    line = first_line(body).rstrip("\r")
    if not line.startswith("Owner:"):
        return "none", None
    m = _OWNER.match(line)
    return ("ok", m.group(1)) if m else ("bad", None)


def owner_line(name, machine, note=None):
    if not NAME.match(name):
        raise ValueError(f"bad session name {name!r}")
    inner = machine + (f", {note}" if note else "")
    clean_text(inner, "machine and note", multiline=False)   # no tab, control or bidi character
    if not inner.strip() or _NOTE_BAD.search(inner) or len(inner) > 200:
        raise ValueError("machine and note: one line, no parentheses, at most 200 characters")
    line = f"Owner: session {name} ({inner}). Others read only."
    if owner_of(line) != ("ok", name):
        raise ValueError("the Owner line does not read back as its own form")
    return line


def strip_owner(body):
    """The body without its Owner line (and the blank line right after it, if any)."""
    if not first_line(body).startswith("Owner:"):
        return body
    rest = body.split("\n", 1)[1] if "\n" in body else ""
    for blank in ("\r\n", "\n"):
        if rest.startswith(blank):
            return rest[len(blank):]
    return rest


def later_owner_lines(body):
    """Lines after the first that start with "Owner:": stripping the first would make one of
    them the Owner line, so a body with any is never written."""
    return [l.rstrip("\r") for l in body.split("\n")[1:] if l.startswith("Owner:")]


def shown(text, multiline):
    """Text from GitHub made safe for a terminal: control, bidi and separator characters (an
    escape sequence could retitle the terminal or write the clipboard) shown as \\xNN/\\uNNNN."""
    out = []
    for ch in text:
        if multiline and ch in "\n\t":
            out.append(ch)
        elif unicodedata.category(ch) in ("Cc", "Cs") or ch in _BIDI_AND_SEPARATORS:
            out.append(f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    return "".join(out)


def with_owner(body, line):
    return line + "\n\n" + strip_owner(body)


def clean_text(text, what, multiline):
    """Refuse control characters (other than newline and tab in a body); CRLF -> LF."""
    text = text.replace("\r\n", "\n")
    for ch in text:
        if ch in "\n\t" and multiline:
            continue
        if unicodedata.category(ch) in ("Cc", "Cs") or ch in _BIDI_AND_SEPARATORS:
            raise ValueError(f"{what} has a control character (U+{ord(ch):04X})")
    return text


def check_title(title):
    title = clean_text(title, "title", multiline=False).strip()
    if not title:
        raise ValueError("title is empty")
    if len(title) > MAX_TITLE:
        raise ValueError(f"title is over {MAX_TITLE} characters")
    return title


def check_body(body):
    body = clean_text(body, "body", multiline=True)
    if len(body) > MAX_BODY:
        raise ValueError(f"body is {len(body)} characters, over {MAX_BODY}: link a file instead")
    return body


def check_body_exact(body):
    """check_body, but the body is kept as it is (CRLF too): for a write that must leave every
    byte of the old body in place (note, done --note-file)."""
    check_body(body)
    if len(body) > MAX_BODY:
        raise ValueError(f"body is {len(body)} characters, over {MAX_BODY}: link a file instead")
    return body


# -- notes: "Note DATE (session NAME):" and its text, inserted above the last Links: line ------

NOTE_HEADER = re.compile(r"^Note (\d{4}-\d{2}-\d{2}) \(session ([A-Za-z0-9][A-Za-z0-9._-]{0,63})\):$")


def check_note(text):
    """A note's text (already clean_text'ed: LF, no control character), blank lines around it
    dropped. Refused (ValueError): empty, or a line a reader or gh-board would take for something
    else (an Owner line, the Links: line, a note header)."""
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise ValueError("the note is empty")
    for l in lines:
        if l.startswith("Owner:"):
            raise ValueError("a note line starts with Owner: (only line 1 of a body may be an "
                             "Owner line, and only gh-board writes it)")
        if l.startswith("Links:"):
            raise ValueError("a note line starts with Links: (the item has one Links: line, at "
                             "the end; edit it with gh-board edit)")
        if NOTE_HEADER.match(l):
            raise ValueError("a note line looks like a note header")
    return "\n".join(lines)


def eol_of(body):
    return "\r\n" if "\r\n" in body else "\n"


def note_present(body, name, note):
    """True if `body` already has this session's note with exactly this text."""
    lines = body.replace("\r\n", "\n").split("\n")
    nl = note.split("\n")
    for i, l in enumerate(lines):
        m = NOTE_HEADER.match(l)
        if m and m.group(2) == name and lines[i + 1:i + 1 + len(nl)] == nl:
            end = i + 1 + len(nl)
            if end == len(lines) or lines[end] == "":
                return True
    return False


def with_note(body, name, date, note):
    """`body` with the note block inserted above its last Links: line (at the end if it has
    none). Every byte of `body` stays: the result is before + block + after, where body ==
    before + after. Lines of the block end like the body's (CRLF if the body has any)."""
    if not NAME.match(name) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise ValueError("internal: bad note name or date")
    eol = eol_of(body)
    block = eol.join([f"Note {date} (session {name}):"] + note.split("\n"))
    at, off = None, 0
    for l in body.split("\n"):
        if l.startswith("Links:"):
            at = off
        off += len(l) + 1
    before, after = (body, "") if at is None else (body[:at], body[at:])
    if not before or before.endswith(eol + eol) or before.endswith("\n\n"):
        sep = ""
    elif before.endswith("\n"):
        sep = eol
    else:
        sep = eol + eol
    new = before + sep + block + (eol + eol if after else "") + after
    if not (new.startswith(before) and new.endswith(after) and len(new) > len(body)):
        raise ValueError("internal: the note would change the body around it")
    return new


def int_value(v):
    """The integer of a number field's value, or None if it has none or is not a whole number >= 1."""
    if v is None or not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    if not math.isfinite(v) or v != int(v) or v < 1:
        return None
    return int(v)


def next_id(items):
    """Highest ID + 1 over every item with a number in the ID field (a broken one counts too)."""
    hi = 0
    for it in items:
        v = it.id_raw
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v):
            hi = max(hi, math.floor(v))
    return hi + 1


def plan_check(items, status_names):
    """What check finds: (fixes, problems, notes).

    fixes: ("id", item, new_id, reason) and ("clear_order", item, reason), in the order to do them.
    problems: text lines (exit 1). notes: text lines (no effect on the exit code).
    status_names: option id -> status name.
    """
    fixes, problems, notes = [], [], []
    nxt = next_id(items)

    def label(it):
        n = int_value(it.id_raw)
        return f"item {n}" if n is not None else it.pvti

    # IDs: duplicates (the oldest keeps it), missing (next free), broken (reported only).
    by_id = {}
    for it in items:
        n = int_value(it.id_raw)
        if it.id_raw is None:
            continue
        if n is None:
            problems.append(f"{it.pvti}: ID {it.id_raw!r} is not a whole number >= 1 (fix by hand)")
            continue
        by_id.setdefault(n, []).append(it)
    renumber = []
    for n, group in sorted(by_id.items()):
        if len(group) > 1:
            group = sorted(group, key=lambda i: (i.created_at, i.pvti))
            for it in group[1:]:
                renumber.append((it, f"ID {n} is also {group[0].pvti} (older): the newer item"))
    for it in items:
        if it.id_raw is None:
            renumber.append((it, "no ID"))
    writable = [r for r in renumber if r[0].type == "DRAFT_ISSUE" and not r[0].archived]
    for it, why in renumber:
        if (it, why) not in writable:
            problems.append(f"{it.pvti}: {why}, but it is "
                            f"{'archived' if it.archived else 'a ' + it.type}: never written (fix by hand)")
    for it, why in sorted(writable, key=lambda x: (x[0].created_at, x[0].pvti)):
        fixes.append(("id", it, nxt, f"{it.pvti}: {why} -> ID {nxt}"))
        nxt += 1
    final = set(by_id)
    final.update(f[2] for f in fixes if f[0] == "id")
    if final:
        gaps = [n for n in range(1, max(final) + 1) if n not in final]
        if gaps:
            problems.append("ID gap (reported only, never renumbered): missing "
                            + ", ".join(str(g) for g in gaps))

    for it in items:
        lb = label(it)
        if it.type != "DRAFT_ISSUE":
            problems.append(f"{lb}: is a {it.type}, not a draft item")
        if it.archived:
            problems.append(f"{lb}: is archived (Done items stay on the board): unarchive it")
        if it.status_option is None:
            problems.append(f"{lb}: has no Status")
            status = None
        else:
            status = status_names.get(it.status_option)
            if status is None:
                problems.append(f"{lb}: Status option {it.status_option} is not Todo/In Progress/Done")
        if it.order_raw is not None:
            if status == "Done" and it.type == "DRAFT_ISSUE" and not it.archived:
                fixes.append(("clear_order", it, f"{lb}: Order {it.order_raw:g} on a Done item -> cleared"))
            elif status == "Done":
                problems.append(f"{lb}: Order on a Done item, but it is not a writable draft (fix by hand)")
            elif int_value(it.order_raw) is None:
                problems.append(f"{lb}: Order {it.order_raw!r} is not a whole number >= 1")
        if it.body is None:
            continue
        ostate, oname = owner_of(it.body)
        if later_owner_lines(it.body):
            problems.append(f"{lb}: an Owner: line after the first line (only line 1 may be one)")
        if ostate == "bad":
            problems.append(f"{lb}: malformed Owner line: {first_line(it.body)[:120]!r}")
        elif ostate == "ok" and status == "Done":
            problems.append(f"{lb}: Done but has an Owner line (session {oname}): its owner or a person (--override) clears it")
        elif ostate == "ok" and status == "Todo":
            problems.append(f"{lb}: Todo but has an Owner line (session {oname})")
        elif ostate == "none" and status == "In Progress":
            notes.append(f"{lb}: In Progress without an Owner line")
        if len(it.body) > MAX_BODY:
            problems.append(f"{lb}: body is {len(it.body)} characters, over {MAX_BODY}")
        if not re.search(r"(?m)^Links:", it.body):
            notes.append(f"{lb}: no Links: line")
    return fixes, problems, notes
