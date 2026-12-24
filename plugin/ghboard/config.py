"""Board configs: ~/.config/gh-board/<board>.json (local only, mode 600), and the never list.

A config binds a board to one repo ("repo": "Owner/Name"). A command works on the board bound
to the git repo of the current folder (its "origin" remote); naming another board is refused
unless --override is given and a person types "y" on the terminal (logged).

  {"owner": "Login", "number": 3, "title": "Project title", "repo": "Login/Repo",
   "project": "PVT_…",
   "status": {"field": "PVTSSF_…", "Todo": "…", "In Progress": "…", "Done": "…"},
   "order": "PVTF_…", "id": "PVTF_…"}

Optional: "allow": [{"rule": "email", "text": "the exact text", "reason": "why it may go"}]: hits
of the privacy scan (privacy.py) a person lets through, each for one rule and one exact text.

Optional: "org": "OrgLogin": the board is that organization's Project N (owner stays the gh
login of the person who runs gh-board). Without it the board is a Project of the user "owner".

~/.config/gh-board/never.json (optional): a JSON list of Projects gh-board must never use, e.g.
[1, 2, "SomeOrg/3"]: a plain number is a Project of the logged-in user, "Owner/N" Project N of
that user or organization. A config or init for one of them is a safeguard stop.
"""

import json
import os
import re
import stat
import subprocess
from pathlib import Path

from .errors import ConfigError, SafeguardStop
from .terminal import confirm

STATUSES = ("Todo", "In Progress", "Done")
BOARD_NAME = re.compile(r"^(?!never$)[a-z0-9][a-z0-9-]{0,39}$")   # never.json is the never list
_LOGIN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
_IDS = {
    "project": re.compile(r"^PVT_[A-Za-z0-9_-]{1,100}$"),
    "field": re.compile(r"^PVTSSF_[A-Za-z0-9_-]{1,100}$"),
    "number_field": re.compile(r"^PVTF_[A-Za-z0-9_-]{1,100}$"),
    "option": re.compile(r"^[A-Za-z0-9_-]{1,64}$"),
}
KEYS = {"owner", "number", "title", "repo", "project", "status", "order", "id"}
OPTIONAL_KEYS = {"allow", "org"}
ALLOW_KEYS = {"rule", "text", "reason"}


def config_dir():
    return Path.home() / ".config" / "gh-board"


def state_dir():
    return Path.home() / ".local" / "state" / "gh-board"


def _no_dup_keys(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError(f"key {k!r} twice")
        d[k] = v
    return d


def read_private_json(path, what):
    """A JSON file that must be a regular file of this user, not a link, not readable by others."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise ConfigError(f"{what} not found: {path}")
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ConfigError(f"{what} must be a regular file, not a link: {path}")
    if st.st_uid != os.getuid():
        raise ConfigError(f"{what} is not yours: {path}")
    if st.st_mode & 0o077:
        raise ConfigError(f"{what} is open to others (mode {stat.S_IMODE(st.st_mode):o}): "
                          f"run chmod 600 {path}")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as f:
            raw = f.read(1_000_000)
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dup_keys)
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise ConfigError(f"{what} is not valid JSON: {path}: {e}")


_NEVER_ENTRY = re.compile(r"^([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/([1-9][0-9]{0,8})$")


def never_list():
    """(numbers, {(owner login lowercased, number)}) from never.json: a plain number is a Project
    of the logged-in user; "Owner/N" is Project N of that user or organization."""
    path = config_dir() / "never.json"
    if not os.path.lexists(path):
        return set(), set()
    data = read_private_json(path, "never list")
    numbers, pairs = set(), set()
    if not isinstance(data, list):
        data = None
    for n in data or []:
        m = _NEVER_ENTRY.match(n) if isinstance(n, str) else None
        if type(n) is int and n > 0:
            numbers.add(n)
        elif m:
            pairs.add((m.group(1).lower(), int(m.group(2))))
        else:
            data = None
            break
    if data is None:
        raise ConfigError("never list must be a JSON list of Project numbers (the user's own) "
                          f"and \"Owner/N\" entries: {path}")
    return numbers, pairs


def on_never_list(number, org=None, owner=None):
    """Is Project `number` of `org` (an organization) or of the user `owner` on the never list?
    A plain number there never names an organization's Project."""
    numbers, pairs = never_list()
    if org:
        return (org.lower(), number) in pairs
    return number in numbers or (owner is not None and (owner.lower(), number) in pairs)


def validate(cfg, where):
    """Check a config's shape and every id's form; returns it. Raises ConfigError."""
    def bad(msg):
        raise ConfigError(f"config {where}: {msg}")

    if not isinstance(cfg, dict):
        bad("not a JSON object")
    if not KEYS <= set(cfg) <= KEYS | OPTIONAL_KEYS:
        missing, extra = KEYS - set(cfg), set(cfg) - KEYS - OPTIONAL_KEYS
        bad(("missing " + ", ".join(sorted(missing)) if missing else "")
            + ("; " if missing and extra else "")
            + ("unknown " + ", ".join(sorted(extra)) if extra else ""))
    if not isinstance(cfg["owner"], str) or not _LOGIN.match(cfg["owner"]):
        bad("owner must be a GitHub login")
    if "org" in cfg and (not isinstance(cfg["org"], str) or not _LOGIN.match(cfg["org"])):
        bad("org must be an organization's login")
    if type(cfg["number"]) is not int or cfg["number"] < 1:
        bad("number must be a positive integer")
    if not isinstance(cfg["title"], str) or not cfg["title"].strip():
        bad("title must be the Project's title")
    if not isinstance(cfg["repo"], str) or not _REPO.match(cfg["repo"]):
        bad('repo must be "Owner/Name"')
    if not isinstance(cfg["project"], str) or not _IDS["project"].match(cfg["project"]):
        bad("project must be a Project id (PVT_…)")
    for k in ("order", "id"):
        if not isinstance(cfg[k], str) or not _IDS["number_field"].match(cfg[k]):
            bad(f"{k} must be a number field id (PVTF_…)")
    st = cfg["status"]
    if not isinstance(st, dict) or set(st) != {"field", *STATUSES}:
        bad('status must have exactly "field", "Todo", "In Progress", "Done"')
    if not isinstance(st["field"], str) or not _IDS["field"].match(st["field"]):
        bad("status.field must be a single select field id (PVTSSF_…)")
    opts = [st[s] for s in STATUSES]
    if not all(isinstance(o, str) and _IDS["option"].match(o) for o in opts):
        bad("each status option id must be a short id")
    if len(set(opts)) != 3:
        bad("the three status option ids must differ")
    if cfg["order"] == cfg["id"]:
        bad("order and id must be different fields")
    if "allow" in cfg:
        _validate_allow(cfg["allow"], bad)
    return cfg


def _validate_allow(allow, bad):
    """Each entry: one known rule, one exact text (one line), a reason."""
    from . import privacy
    if not isinstance(allow, list):
        bad('allow must be a list of {"rule", "text", "reason"}')
    known = privacy.rule_names() if allow else set()
    for i, a in enumerate(allow, 1):
        if not isinstance(a, dict) or set(a) != ALLOW_KEYS:
            bad(f'allow entry {i} must have exactly "rule", "text", "reason"')
        if not isinstance(a["rule"], str) or a["rule"] not in known:
            bad(f"allow entry {i}: rule must be one of: {', '.join(sorted(known))}")
        for k, most in (("text", 300), ("reason", 500)):
            v = a[k]
            if not isinstance(v, str) or not v.strip() or len(v) > most or "\n" in v or "\r" in v:
                bad(f"allow entry {i}: {k} must be one line of 1 to {most} characters")


def load(board):
    if not BOARD_NAME.match(board or ""):
        raise ConfigError(f"bad board name {board!r}: lowercase letters, digits and -")
    cfg = validate(read_private_json(config_dir() / f"{board}.json", "config"), board)
    if on_never_list(cfg["number"], cfg.get("org"), cfg["owner"]):
        whose = f"{cfg['org']}'s " if cfg.get("org") else ""
        raise SafeguardStop(f"STOP: board {board} is {whose}Project {cfg['number']}, which is on "
                            f"the never list ({config_dir() / 'never.json'})")
    return cfg


def all_boards():
    d = config_dir()
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.json")
                  if p.name != "never.json" and BOARD_NAME.match(p.stem))


def parse_remote(url):
    """'Owner/Name' of a github.com remote URL, or None."""
    url = url.strip()
    for pat in (r"^git@github\.com:([^/]+/[^/]+?)(?:\.git)?/?$",
                r"^ssh://git@github\.com(?::22)?/([^/]+/[^/]+?)(?:\.git)?/?$",
                r"^https://(?:[^@/]+@)?github\.com/([^/]+/[^/]+?)(?:\.git)?/?$"):
        m = re.match(pat, url)
        if m and _REPO.match(m.group(1)):
            return m.group(1)
    return None


def folder_repo(cwd=None):
    """'Owner/Name' of the current folder's git repo (remote origin), or None."""
    try:
        p = subprocess.run(["git", "remote", "get-url", "origin"], cwd=cwd,
                           capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return parse_remote(p.stdout.decode("utf-8", "replace"))


def pick(board, override, cwd=None):
    """(board name, config, note): the board for this folder, by its repo.

    board: the --board value or None. override: --override. note: a line for the audit log
    when the override let a mismatch through, else None.
    """
    repo = folder_repo(cwd)
    if board is None:
        if repo is None:
            raise ConfigError("this folder is not in a git repo with a github.com origin: "
                              "run gh-board in the repo of the board (or give --board)")
        matches, broken = [], []
        for b in all_boards():
            try:
                c = load(b)
            except (ConfigError, SafeguardStop) as e:
                broken.append(e.message)
                continue
            if c["repo"].lower() == repo.lower():
                matches.append((b, c))
        if not matches:
            # A broken config may be the one meant for this repo: say so, never guess.
            raise ConfigError(f"no board is bound to repo {repo} (configs in {config_dir()})",
                              "\n".join(broken) or None)
        if len(matches) > 1:
            raise ConfigError(f"more than one board is bound to repo {repo}: "
                              + ", ".join(b for b, _ in matches) + " (give --board)")
        return matches[0][0], matches[0][1], None
    cfg = load(board)
    if repo is not None and cfg["repo"].lower() == repo.lower():
        return board, cfg, None
    here = repo or "no github.com repo"
    if not override:
        raise SafeguardStop(f"STOP: board {board} is bound to repo {cfg['repo']}, but this "
                            f"folder is {here}: run it in that repo")
    # A session reads and writes only its own repo's board: --override here needs a person.
    if not confirm(f"Board {board} is bound to repo {cfg['repo']}; this folder is {here}. "
                   "Use it anyway (--override, logged)? [y/N] "):
        raise SafeguardStop(f"STOP: board {board} is bound to repo {cfg['repo']}, but this "
                            f"folder is {here}: --override on another repo's board needs a "
                            "person (a \"y\" typed on the terminal); none was typed")
    return board, cfg, f"repo scope overridden: board {board} ({cfg['repo']}) from {here}"
