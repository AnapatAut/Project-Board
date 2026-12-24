"""gh-board init: read a Project's ids from GitHub and write its board config, after a "y"
typed on the terminal (/dev/tty), not from a pipe. This stops a session from writing a config
by accident; it does not stop one that sets out to (it could fake a terminal, or write the file
by hand): the never list, the project check and the repo scope still apply to every command.

It only reads GitHub. --org ORG: the board is that organization's Project (else one of the
logged-in user's). It refuses a public Project, one on the never list, a config that already
exists, a Project that is not linked to the repo on GitHub (so a repo is never bound to another
repo's board), and a Project whose fields are not exactly: Status (single select with the
options Todo, In Progress, Done), ID (number), Order (number).
"""

import json
import os

from . import config, gh
from .terminal import confirm
from .board import PUBLIC_STOP, WHO_READ, link_problem, owner_problem
from .errors import ConfigError, GhError, Refused, SafeguardStop, UsageError

INIT_READ = """query InitRead($owner:String!,$number:Int!){viewer{login}
 board: repositoryOwner(login:$owner){__typename login ... on ProjectV2Owner{projectV2(number:$number){
 id number title public closed owner{__typename ... on User{login} ... on Organization{login}}
 repositories(first:100){totalCount nodes{nameWithOwner}}
 fields(first:50){pageInfo{hasNextPage} nodes{__typename
  ... on ProjectV2Field{id name dataType}
  ... on ProjectV2SingleSelectField{id name dataType options{id name}}}}}}}}"""


def build(board, number, repo, org=None):
    if not config.BOARD_NAME.match(board or ""):
        raise UsageError(f"bad board name {board!r}: lowercase letters, digits and -")
    if org is not None and not config._LOGIN.match(org):
        raise UsageError(f"bad --org {org!r}: an organization's login")
    if config.on_never_list(number, org):
        whose = f"{org}'s " if org else ""
        raise SafeguardStop(f"STOP: {whose}Project {number} is on the never list")
    path = config.config_dir() / f"{board}.json"
    if os.path.lexists(path):
        raise Refused(f"{path} exists: gh-board init never overwrites a config")
    if repo is None:
        repo = config.folder_repo()
        if repo is None:
            raise UsageError("this folder has no github.com origin: give --repo Owner/Name")
    login = (gh.read(WHO_READ, {}).get("viewer") or {}).get("login")
    if not isinstance(login, str) or not config._LOGIN.match(login):
        raise SafeguardStop(f"STOP: GitHub gave no login for this gh ({login!r})")
    if org is None and config.on_never_list(number, None, login):
        raise SafeguardStop(f"STOP: {login}/{number} is on the never list")
    kind, who = ("Organization", org) if org else ("User", login)
    try:
        d = gh.read(INIT_READ, {"owner": who, "number": number})
    except GhError as e:
        if e.no_project:
            raise SafeguardStop(f"STOP: {who} has no Project {number}", e.message)
        raise
    v = d.get("viewer") or {}
    if not isinstance(v.get("login"), str) or v["login"].lower() != login.lower():
        raise SafeguardStop(f"STOP: gh's login changed during init ({login} -> {v.get('login')!r})")
    o = d.get("board")
    if not isinstance(o, dict):
        raise SafeguardStop(f"STOP: GitHub knows no {kind} {who}")
    wrong = owner_problem(o, kind, who)
    if wrong:
        raise SafeguardStop("STOP: " + wrong)
    p = o.get("projectV2")
    if not isinstance(p, dict):
        raise SafeguardStop(f"STOP: {who} has no Project {number}")
    wrong = owner_problem(p.get("owner"), kind, who, f"Project {number}")
    if wrong:
        raise SafeguardStop("STOP: " + wrong)
    if p.get("public") is not False:
        raise SafeguardStop(PUBLIC_STOP)
    if p.get("number") != number:
        raise SafeguardStop(f"STOP: asked for Project {number}, GitHub answered {p.get('number')}")
    unlinked = link_problem(p, repo, number)
    if unlinked:
        raise Refused(f"{unlinked} (Project {number} is {p.get('title')!r})")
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
        "owner": login, "number": number, "title": p.get("title"), "repo": repo,
        "project": p.get("id"),
        "status": {"field": st.get("id"), "Todo": opts["Todo"],
                   "In Progress": opts["In Progress"], "Done": opts["Done"]},
        "order": one("Order", "NUMBER").get("id"), "id": one("ID", "NUMBER").get("id"),
    }
    if org:
        cfg["org"] = o.get("login")
    config.validate(cfg, board)
    return path, cfg


def write(path, cfg):
    d = config.config_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    if os.path.islink(d):
        raise ConfigError(f"{d} is a link")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(cfg, indent=2) + "\n")


def cmd_init(board, number, repo, print_only, org=None):
    path, cfg = build(board, number, repo, org)
    text = json.dumps(cfg, indent=2)
    print(f"config for board {board}: {path}\n{text}", flush=True)
    if print_only:
        return 0
    if not confirm(f"Write {path}? [y/N] "):
        raise Refused("not written (no \"y\" typed on the terminal)")
    write(path, cfg)
    print(f"written: {path} (mode 600)")
    return 0
