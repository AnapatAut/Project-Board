"""The privacy scan: the text a write sends to GitHub is checked first; a hit refuses the write.

What is scanned is the text the caller gives (a title, a body file or stdin, a note, a
--not-needed reason, an Owner-line note; for edit, the lines that are new against the body on
the board). gh-board's own lines (the Owner line with its machine, a note header) are scanned
only on an organization's board, where every member sees them. Text that is already on GitHub
is not.

Rules:
  - privacy-rules next to the ghboard package (the repo's git hooks read the same file): one
    "name regex" per line, matched anywhere in a line;
  - private names, from each of these lists that exists: ~/.config/gh-board/private-names,
    ~/.config/devproc/private-names, and privacy-local in this folder's git common dir. One name
    per line ("#" lines and blank lines skipped), matched in any case where no letter or digit
    touches it. A list must be a regular file of this user that no one else can write.

A hit is let through only by an entry in the board config's "allow" list,
{"rule": NAME, "text": THE EXACT TEXT, "reason": WHY}, which a person writes (gh-board's guard
refuses sessions any edit there): there is no flag for it. A refusal names the rule and the place
(line, column, length), never the text, so a secret does not land in a session's transcript.
A rules file or list that cannot be read stops the write too: the scan never passes by failing.
"""

import difflib
import os
import re
import stat
import subprocess
from pathlib import Path

from .errors import ConfigError, Refused

RULES_FILE = Path(__file__).resolve().parent.parent / "privacy-rules"
NAME_RULE = "private-name"
RULE_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_RULE_LINE = re.compile(r"^([a-z0-9][a-z0-9-]{0,39})[ \t]+(\S.*)$")
_EDGE_BEFORE, _EDGE_AFTER = r"(?<![^\W_])", r"(?![^\W_])"   # no letter or digit touches it
MAX_NAMES_BYTES = 1_000_000


def load_rules():
    """[(name, compiled regex)] from the rules file. ConfigError (exit 2) if it is missing or
    broken: a write is never sent unscanned."""
    try:
        text = RULES_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"privacy rules not readable ({RULES_FILE}): {e}: nothing sent")
    rules, seen = [], set()
    for n, line in enumerate(text.split("\n"), 1):
        if not line.strip() or line.startswith("#"):
            continue
        m = _RULE_LINE.match(line)
        if not m:
            raise ConfigError(f"privacy rules line {n} is not \"name regex\" ({RULES_FILE}): "
                              "nothing sent")
        name, rx = m.groups()
        if name in seen or name == NAME_RULE:
            raise ConfigError(f"privacy rules line {n}: the name {name} is taken: nothing sent")
        seen.add(name)
        try:
            # @TESTUSERS@: the test users tools/privacy-check.sh allows in home paths; none here.
            rules.append((name, re.compile(rx.replace("@TESTUSERS@", "(?!)"), re.ASCII)))
        except re.error as e:
            raise ConfigError(f"privacy rules line {n} ({name}) does not compile: {e}: nothing sent")
    if not rules:
        raise ConfigError(f"no privacy rules in {RULES_FILE}: nothing sent")
    return rules


def rule_names():
    return {n for n, _ in load_rules()} | {NAME_RULE}


def _git_common_dir(cwd=None):
    try:
        p = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           cwd=cwd, capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    d = p.stdout.decode("utf-8", "replace").strip()
    return Path(d) if d else None


def name_lists(cwd=None):
    """The private-name lists to read, in order (each one only if it exists)."""
    home = Path.home()
    paths = [home / ".config" / "gh-board" / "private-names",
             home / ".config" / "devproc" / "private-names"]
    g = _git_common_dir(cwd)
    if g is not None:
        paths.append(g / "privacy-local")
    return paths


def _read_list(path):
    """The names in one list, or None if it does not exist. ConfigError if it is not safe."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConfigError(f"private-names list {path} not readable: {e}: nothing sent")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"private-names list {path} must be a regular file, not a link: "
                          "nothing sent")
    if st.st_uid != os.getuid():
        raise ConfigError(f"private-names list {path} is not yours: nothing sent")
    if st.st_mode & 0o022:
        raise ConfigError(f"private-names list {path} can be written by others (mode "
                          f"{stat.S_IMODE(st.st_mode):o}): run chmod 600 {path}: nothing sent")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(MAX_NAMES_BYTES + 1)
        if len(raw) > MAX_NAMES_BYTES:
            raise ConfigError(f"private-names list {path} is over {MAX_NAMES_BYTES} bytes: "
                              "nothing sent")
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"private-names list {path} not readable: {e}: nothing sent")
    names = []
    for line in text.split("\n"):
        line = line.strip()
        if line and not line.startswith("#"):
            names.append(line)
    return names


def load_names(cwd=None):
    """One compiled regex for every private name of every list, or None if there are none."""
    names = set()
    for p in name_lists(cwd):
        got = _read_list(p)
        if got:
            names.update(got)
    if not names:
        return None
    alt = "|".join(re.escape(n) for n in sorted(names, key=lambda n: (-len(n), n)))
    return re.compile(f"{_EDGE_BEFORE}(?:{alt}){_EDGE_AFTER}", re.IGNORECASE)


def lines_of(text):
    """[(line number, line)] of a text, CRs at line ends dropped."""
    return [(i, l.rstrip("\r")) for i, l in enumerate(text.split("\n"), 1)]


def find(parts, allow=(), cwd=None):
    """The hits in `parts`: [(label, [(line number or None, line)])]. Each hit is
    (label, line number or None, column, length, rule); an allowed one is left out."""
    checks = load_rules()
    names = load_names(cwd)
    if names is not None:
        checks = checks + [(NAME_RULE, names)]
    allowed = {(a["rule"], a["text"]) for a in allow}
    hits = []
    for label, lines in parts:
        for no, line in lines:
            for rule, rx in checks:
                for m in rx.finditer(line):
                    if not m.group(0) or (rule, m.group(0)) in allowed:
                        continue
                    hits.append((label, no, m.start() + 1, len(m.group(0)), rule))
    return hits


def new_lines(old, new):
    """[(line number in new, line)] for the lines of `new` that are not in `old` (inserted or
    changed); lines kept from `old`, moved or not, are left out. CRLF counts as LF."""
    a = old.replace("\r\n", "\n").split("\n")
    b = new.replace("\r\n", "\n").split("\n")
    out = []
    for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            out.extend((j + 1, b[j]) for j in range(j1, j2))
    return out


def place(label, no, col, length):
    where = f"{label} line {no}" if no is not None else label
    return f"{where}, column {col} ({length} characters)"


def one_line(text):
    """A one-line value (a title, a reason) for check(): its place has no line number."""
    return None if text is None else [(None, text)]


HINT = ("remove it; for a false alarm a person adds {\"rule\", \"text\", \"reason\"} "
        "to \"allow\" in the board's config")
OWN_HINT = ("this is a line gh-board writes, and on an organization's board every member sees "
            "it: give --machine a name the team may see (or use a session name that is not "
            "private); for a false alarm a person adds an \"allow\" entry")


def check(ctx, parts, hint=HINT):
    """Refuse (exit 1, nothing sent) if `parts` has a hit. parts: [(label, value)], value a
    whole text (its lines numbered), one_line(text), [(line number, line)] for chosen lines, or
    None (skipped)."""
    norm = []
    for label, text in parts:
        if text is None:
            continue
        norm.append((label, lines_of(text) if isinstance(text, str) else text))
    allow = ctx.cfg.get("allow", []) if ctx is not None else []
    hits = find(norm, allow)
    if not hits:
        return
    lines = [f"{place(label, no, col, length)}: rule {rule}" for label, no, col, length, rule in hits]
    lines.append(hint)
    raise Refused(f"privacy: refused, nothing sent: the text has {len(hits)} "
                  f"hit{'s' if len(hits) != 1 else ''} (rule and place below; the text is not shown)",
                  "\n".join(lines))
