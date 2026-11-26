"""gh-board init: read a Project's ids from GitHub and write its board config, after a "y"
typed on the terminal (/dev/tty), not from a pipe. This stops a session from writing a config
by accident; it does not stop one that sets out to (it could fake a terminal, or write the file
by hand): the never list, the project check and the repo scope still apply to every command.

It only reads GitHub. It refuses a public Project, one on the never list, a config that already
exists, and a Project whose fields are not exactly: Status (single select with the options
Todo, In Progress, Done), ID (number), Order (number).
"""

import json
import os

from . import config, gh
from .board import PUBLIC_STOP
from .errors import ConfigError, GhError, Refused, SafeguardStop, UsageError

INIT_READ = """query InitRead($number:Int!){viewer{login projectV2(number:$number){
 id number title public closed
 fields(first:50){pageInfo{hasNextPage} nodes{__typename
  ... on ProjectV2Field{id name dataType}
  ... on ProjectV2SingleSelectField{id name dataType options{id name}}}}}}}"""


def build(board, number, repo):
    if not config.BOARD_NAME.match(board or ""):
        raise UsageError(f"bad board name {board!r}: lowercase letters, digits and -")
    if number in config.never_numbers():
        raise SafeguardStop(f"STOP: Project {number} is on the never list")
    path = config.config_dir() / f"{board}.json"
    if os.path.lexists(path):
        raise Refused(f"{path} exists: gh-board init never overwrites a config")
    if repo is None:
        repo = config.folder_repo()
        if repo is None:
            raise UsageError("this folder has no github.com origin: give --repo Owner/Name")
    try:
        d = gh.read(INIT_READ, {"number": number})
    except GhError as e:
        if e.no_project:
            raise SafeguardStop(f"STOP: no Project {number} for this login", e.message)
        raise
    v = d.get("viewer") or {}
    p = v.get("projectV2")
    if not isinstance(p, dict):
        raise SafeguardStop(f"STOP: {v.get('login')} has no Project {number}")
    if p.get("public") is not False:
        raise SafeguardStop(PUBLIC_STOP)
    if p.get("number") != number:
        raise SafeguardStop(f"STOP: asked for Project {number}, GitHub answered {p.get('number')}")
    f = p.get("fields") or {}
    if (f.get("pageInfo") or {}).get("hasNextPage"):
        raise Refused("the Project has over 50 fields: gh-board cannot read them all safely")
    by_name = {}
    for n in f.get("nodes") or []:
        if n and n.get("name"):
            by_name.setdefault(n["name"], []).append(n)

    def one(name, dtype):
        got = by_name.get(name, [])
        if len(got) != 1:
            raise Refused(f"the Project needs exactly one field {name!r} ({dtype}); it has {len(got)}")
        if got[0].get("dataType") != dtype:
            raise Refused(f"field {name!r} is {got[0].get('dataType')}, not {dtype}")
        return got[0]

    st = one("Status", "SINGLE_SELECT")
    opts = {o.get("name"): o.get("id") for o in st.get("options") or []}
    if set(opts) != {"Todo", "In Progress", "Done"}:
        raise Refused("Status must have exactly the options Todo, In Progress, Done; it has: "
                      + ", ".join(sorted(map(str, opts))))
    cfg = {
        "owner": v.get("login"), "number": number, "title": p.get("title"), "repo": repo,
        "project": p.get("id"),
        "status": {"field": st.get("id"), "Todo": opts["Todo"],
                   "In Progress": opts["In Progress"], "Done": opts["Done"]},
        "order": one("Order", "NUMBER").get("id"), "id": one("ID", "NUMBER").get("id"),
    }
    config.validate(cfg, board)
    return path, cfg


def confirm(prompt):
    """A y/N answer typed on the terminal; no terminal: no."""
    try:
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError:
        return False
    try:
        os.write(fd, prompt.encode())
        answer = b""
        while not answer.endswith(b"\n") and len(answer) < 100:
            chunk = os.read(fd, 100)
            if not chunk:
                break
            answer += chunk
    finally:
        os.close(fd)
    return answer.decode("utf-8", "replace").strip().lower() in ("y", "yes")


def write(path, cfg):
    d = config.config_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.path.islink(d):
        raise ConfigError(f"{d} is a link")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(cfg, indent=2) + "\n")


def cmd_init(board, number, repo, print_only):
    path, cfg = build(board, number, repo)
    text = json.dumps(cfg, indent=2)
    print(f"config for board {board}: {path}\n{text}", flush=True)
    if print_only:
        return 0
    if not confirm(f"Write {path}? [y/N] "):
        raise Refused("not written (no \"y\" typed on the terminal)")
    write(path, cfg)
    print(f"written: {path} (mode 600)")
    return 0
