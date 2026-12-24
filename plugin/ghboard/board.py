"""Reading a board, with the project check on every read and the item check before every write.

Project check (every GitHub answer): the viewer is the config's owner (the person whose gh login
it is); the board's owner (the config's org, else that user), read as repositoryOwner(login), is
of that kind and login, and so is the Project's own owner; its projectV2(number) has the config's
id, number and title, is not public, and is linked to the config's repo on GitHub (so a config
cannot bind a repo to another repo's board). Item check: the item's
project is the config's Project, it is a draft item, not archived. Fields are read by their
ids from the config, never by name.
"""

from dataclasses import dataclass

from . import gh, rules
import re

from .errors import BoardError, GhError, SafeguardStop, UsageError

_PROJECT = ("id number title public closed viewerCanUpdate "
            "owner{__typename ... on User{login} ... on Organization{login}} "
            "repositories(first:100){totalCount nodes{nameWithOwner}}")

_ITEM = """id type isArchived createdAt project{id}
content{__typename ... on DraftIssue{id title body}}
fieldValues(first:50){pageInfo{hasNextPage} nodes{__typename
 ... on ProjectV2ItemFieldNumberValue{number field{... on ProjectV2Field{id}}}
 ... on ProjectV2ItemFieldSingleSelectValue{optionId field{... on ProjectV2SingleSelectField{id}}}}}"""

# The board's owner (a user or an organization) by its login; its Project by number.
_BOARD = ("board: repositoryOwner(login:$owner){__typename login ... on ProjectV2Owner{"
          "projectV2(number:$number){%s}}}")

BOARD_READ = ("query BoardRead($owner:String!,$number:Int!,$after:String){viewer{login}\n "
              + _BOARD % (_PROJECT + "\n  items(first:100,after:$after,archivedStates:[ARCHIVED,"
                          "NOT_ARCHIVED]){totalCount\n   pageInfo{hasNextPage endCursor} nodes{"
                          + _ITEM + "}}") + "}")

ITEM_READ = ("query ItemRead($owner:String!,$number:Int!,$item:ID!){viewer{login}\n "
             + _BOARD % _PROJECT
             + "\n node(id:$item){__typename ... on ProjectV2Item{" + _ITEM + "}}}")

WHO_READ = "query Who{viewer{login}}"

PUBLIC_STOP = "STOP: the Project is public; every draft is exposed"
PAGE_TRIES = 3


def board_owner(cfg):
    """(GitHub type, login) of the board's owner: the config's org, else its owner (a user)."""
    return ("Organization", cfg["org"]) if cfg.get("org") else ("User", cfg["owner"])


def owner_problem(o, kind, login, what=None):
    """Why `o` (a GitHub owner {__typename, login}) is not the `kind` `login`, or None. what:
    the Project it owns (None: `o` is the owner itself, read by its login)."""
    if not isinstance(o, dict):
        return f"GitHub gave no owner for {what or login}"
    got_kind, got = o.get("__typename"), o.get("login")
    if got_kind != kind or not isinstance(got, str) or got.lower() != login.lower():
        if what is None:
            return (f"{got!r} on GitHub is a {got_kind or 'nothing'}, not the {kind} {login} "
                    "the config names")
        return (f"{what} is owned by {got_kind or '?'} {got!r}, not {kind} {login} "
                "(the config's)")
    return None


def link_problem(p, repo, number):
    """Why Project `p` (a GitHub answer with repositories) is not linked to `repo`, or None."""
    r = p.get("repositories")
    nodes = r.get("nodes") if isinstance(r, dict) else None
    if not isinstance(nodes, list) or not isinstance(r.get("totalCount"), int):
        return f"GitHub gave no linked repositories for Project {number}"
    if r["totalCount"] > len(nodes):
        return (f"Project {number} is linked to {r['totalCount']} repositories, more than gh-board "
                "reads: it cannot check the link to this repo")
    names = {n.get("nameWithOwner", "").lower() for n in nodes if isinstance(n, dict)
             and isinstance(n.get("nameWithOwner"), str)}
    if repo.lower() not in names:
        return (f"Project {number} is not linked to repo {repo} on GitHub: link it there "
                "(the Project's settings, or the repo's Projects tab), or this is the wrong "
                "Project for this repo")
    return None


@dataclass
class Item:
    pvti: str
    type: str
    archived: bool
    created_at: str
    project_id: str
    draft_id: object      # DI_… or None (not a draft)
    title: object
    body: object
    id_raw: object        # the ID field's number (float) or None
    order_raw: object     # the Order field's number or None
    status_option: object  # the Status option id or None

    @property
    def num(self):
        return rules.int_value(self.id_raw)


class Board:
    def __init__(self, name, cfg):
        self.name = name
        self.cfg = cfg
        self.status_names = {cfg["status"][s]: s for s in ("Todo", "In Progress", "Done")}

    # -- checks -------------------------------------------------------------------------
    def check_project(self, d, for_write):
        """The project check on one whole answer (viewer and board). Raises SafeguardStop."""
        c = self.cfg
        viewer = d.get("viewer") if isinstance(d, dict) else None
        if not isinstance(viewer, dict):
            raise SafeguardStop("STOP: no viewer in GitHub's answer")
        login = viewer.get("login")
        if not isinstance(login, str) or login.lower() != c["owner"].lower():
            raise SafeguardStop(f"STOP: gh is logged in as {login!r}, not {c['owner']} "
                                "(the board's owner): check GH_TOKEN and gh auth status")
        kind, who = board_owner(c)
        o = d.get("board")
        if not isinstance(o, dict):
            raise SafeguardStop(f"STOP: GitHub knows no {kind} {who} (the board's owner)")
        wrong = owner_problem(o, kind, who)
        if wrong:
            raise SafeguardStop("STOP: " + wrong)
        p = o.get("projectV2")
        if not isinstance(p, dict):
            raise SafeguardStop(f"STOP: {who} has no Project {c['number']}")
        wrong = owner_problem(p.get("owner"), kind, who, f"Project {c['number']}")
        if wrong:
            raise SafeguardStop("STOP: " + wrong)
        if p.get("public") is not False:
            raise SafeguardStop(PUBLIC_STOP)
        got = (p.get("id"), p.get("number"), p.get("title"))
        want = (c["project"], c["number"], c["title"])
        if got != want:
            raise SafeguardStop(
                f"STOP: Project {c['number']} is not the configured one",
                f"configured: id {want[0]}, number {want[1]}, title {want[2]!r}\n"
                f"on GitHub:  id {got[0]}, number {got[1]}, title {got[2]!r}")
        unlinked = link_problem(p, c["repo"], c["number"])
        if unlinked:
            raise SafeguardStop("STOP: " + unlinked)
        if for_write:
            if p.get("closed") is not False:
                raise SafeguardStop("STOP: the Project is closed: no writes")
            if p.get("viewerCanUpdate") is not True:
                raise SafeguardStop("STOP: GitHub says this login cannot update the Project")
        return p

    def check_item(self, node, pvti):
        """The item check: an item of this Project, a draft, not archived. Returns its Item."""
        if not isinstance(node, dict) or node.get("__typename") != "ProjectV2Item":
            raise SafeguardStop(f"STOP: {pvti} is not a Project item")
        it = self._item(node)
        if it.pvti != pvti:
            raise SafeguardStop(f"STOP: asked for {pvti}, GitHub answered {it.pvti}")
        if it.project_id != self.cfg["project"]:
            raise SafeguardStop(f"STOP: {pvti} belongs to another Project ({it.project_id}): "
                                "never written")
        if it.type != "DRAFT_ISSUE" or not it.draft_id:
            raise SafeguardStop(f"STOP: {pvti} is a {it.type}, not a draft item: never written")
        if it.archived:
            raise SafeguardStop(f"STOP: {pvti} is archived: gh-board does not write archived items")
        return it

    # -- parsing ------------------------------------------------------------------------
    def _item(self, n):
        try:
            fv = n["fieldValues"]
            if fv["pageInfo"]["hasNextPage"]:
                raise BoardError(f"item {n['id']} has over 50 field values: gh-board cannot read "
                                 "its ID safely (stopped)")
            vals = {}
            for v in fv["nodes"]:
                f = (v or {}).get("field") or {}
                fid = f.get("id")
                if not fid:
                    continue
                if v["__typename"] == "ProjectV2ItemFieldNumberValue":
                    vals[fid] = v.get("number")
                elif v["__typename"] == "ProjectV2ItemFieldSingleSelectValue":
                    vals[fid] = v.get("optionId")
            content = n.get("content") or {}
            is_draft = content.get("__typename") == "DraftIssue"
            return Item(
                pvti=n["id"], type=n["type"], archived=bool(n["isArchived"]),
                created_at=n["createdAt"], project_id=(n.get("project") or {}).get("id"),
                draft_id=content.get("id") if is_draft else None,
                title=content.get("title") if is_draft else None,
                body=content.get("body") if is_draft else None,
                id_raw=vals.get(self.cfg["id"]), order_raw=vals.get(self.cfg["order"]),
                status_option=vals.get(self.cfg["status"]["field"]),
            )
        except (KeyError, TypeError) as e:
            raise BoardError(f"unexpected answer from GitHub for an item: {e!r}")

    # -- reads --------------------------------------------------------------------------
    def _read(self, document, variables):
        """gh.read; GitHub's "no such Project" (an error, not null) is a safeguard stop."""
        try:
            return gh.read(document, variables)
        except GhError as e:
            if e.no_project:
                # Another login does not see a user's private Project: say which login it was.
                try:
                    login = (gh.read(WHO_READ, {}).get("viewer") or {}).get("login")
                except GhError:
                    login = None
                if isinstance(login, str) and login.lower() != self.cfg["owner"].lower():
                    raise SafeguardStop(f"STOP: gh is logged in as {login!r}, not "
                                        f"{self.cfg['owner']} (the board's owner): check "
                                        "GH_TOKEN and gh auth status", e.message)
                raise SafeguardStop(f"STOP: {board_owner(self.cfg)[1]} has no Project "
                                    f"{self.cfg['number']}", e.message)
            raise

    def read_all(self, for_write=False):
        """Every item, archived ones too, over all pages; the project check on each page.

        The count must match totalCount (else the board changed while read: read again).
        """
        for _ in range(PAGE_TRIES):
            items, after, total = [], None, None
            while True:
                d = self._read(BOARD_READ, {"owner": board_owner(self.cfg)[1],
                                            "number": self.cfg["number"], "after": after})
                p = self.check_project(d, for_write)
                try:
                    conn = p["items"]
                    total = conn["totalCount"]
                    items.extend(self._item(n) for n in conn["nodes"])
                    more, after = conn["pageInfo"]["hasNextPage"], conn["pageInfo"]["endCursor"]
                except (KeyError, TypeError) as e:
                    raise BoardError(f"unexpected answer from GitHub for the items: {e!r}")
                if not more:
                    break
                if not after:
                    raise BoardError("GitHub said there are more items but gave no cursor")
            for i in items:
                if i.project_id != self.cfg["project"]:
                    raise SafeguardStop(f"STOP: {i.pvti} in the list belongs to another Project")
            if len(items) == total and len({i.pvti for i in items}) == total:
                return items
        raise BoardError(f"the board kept changing while read ({PAGE_TRIES} tries): try again")

    def read_item(self, pvti, for_write=False):
        """One item, fresh: project check and item check in the same answer."""
        d = self._read(ITEM_READ, {"owner": board_owner(self.cfg)[1],
                                   "number": self.cfg["number"], "item": pvti})
        self.check_project(d, for_write)
        return self.check_item(d.get("node"), pvti)

    def resolve(self, ref, items=None):
        """The PVTI id for an ITEM argument: N, "item N" or a PVTI id."""
        kind, val = parse_ref(ref)
        if kind == "pvti":
            return val
        items = self.read_all() if items is None else items
        hits = [i for i in items if i.num == val]
        if not hits:
            raise BoardError(f"no item {val} on board {self.name}")
        if len(hits) > 1:
            raise BoardError(f"item {val} is on {len(hits)} items: run gh-board check first")
        return hits[0].pvti

    def status_of(self, it):
        return self.status_names.get(it.status_option) if it.status_option else None


def parse_ref(ref):
    s = ref.strip()
    m = re.fullmatch(r"(?:item\s*)?([1-9][0-9]{0,8})", s, re.IGNORECASE)
    if m:
        return "num", int(m.group(1))
    if re.fullmatch(r"PVTI_[A-Za-z0-9_-]{1,100}", s):
        return "pvti", s
    raise UsageError(f"bad ITEM {ref!r}: give N, \"item N\" or a PVTI_ id")


__all__ = ["Board", "Item", "GhError", "parse_ref", "PUBLIC_STOP"]
