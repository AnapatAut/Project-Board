#!/usr/bin/python3 -I
"""gh-board's tests, against tests/fake-gh (never GitHub). One "ok"/"FAIL" line per check.

  tests/run.py                   every test; exit 0 only if all pass
  GHB_ONLY=REGEX tests/run.py    only the tests whose name matches
  GHB_STOP_AT_FAIL=1             exit 1 at the first FAIL (mutant runs)

Each test runs in a temporary folder of its own: HOME (so the config, lock and log are there),
a git repo whose origin is the board's repo, the fake gh first on PATH, and GH_CONFIG_DIR an
empty folder with GH_TOKEN unset (so even the real gh, if reached, is logged out). After every
test: the fake saw no violation (another mutation, gh called another way, GH_DEBUG) and the
other Projects (another of the owner's, and another user's) are exactly as they were.
"""

import copy
import hashlib
import json
import os
import pty
import re
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
PLUGIN = os.path.join(REPO, "plugin")
GHB = os.path.join(PLUGIN, "bin", "gh-board")
FAKE = os.path.join(REPO, "tests", "fake-gh")
ONLY = re.compile(os.environ.get("GHB_ONLY", ".*"))
STOP = os.environ.get("GHB_STOP_AT_FAIL") == "1"

CFG = {"owner": "tester", "number": 3, "title": "Test Board", "repo": "tester/proj",
       "project": "PVT_test1",
       "status": {"field": "PVTSSF_st", "Todo": "o_todo", "In Progress": "o_prog", "Done": "o_done"},
       "order": "PVTF_ord", "id": "PVTF_id"}
ST = {"Todo": "o_todo", "In Progress": "o_prog", "Done": "o_done"}
FIELDS = [
    {"id": "PVTSSF_st", "name": "Status", "dataType": "SINGLE_SELECT",
     "options": [{"id": "o_todo", "name": "Todo"}, {"id": "o_prog", "name": "In Progress"},
                 {"id": "o_done", "name": "Done"}]},
    {"id": "PVTF_id", "name": "ID", "dataType": "NUMBER"},
    {"id": "PVTF_ord", "name": "Order", "dataType": "NUMBER"},
    {"id": "PVTF_txt", "name": "Notes", "dataType": "TEXT"},
]
LINKS = "\n\nLinks:\n- none yet"

results = {"pass": 0, "fail": 0}


def item(n, num=None, status="Todo", order=None, body=None, title=None, archived=False,
         typ="DRAFT_ISSUE", extra_values=0):
    """An item of the test board; n: its creation rank (and id suffix)."""
    vals = {}
    if num is not None:
        vals["PVTF_id"] = float(num)
    if status is not None:
        vals["PVTSSF_st"] = ST[status]
    if order is not None:
        vals["PVTF_ord"] = float(order)
    it = {"id": f"PVTI_a{n}", "createdAt": f"2026-11-20T10:{n // 60:02d}:{n % 60:02d}Z",
          "values": vals, "type": typ, "archived": archived, "extra_values": extra_values}
    if typ == "DRAFT_ISSUE":
        it["draft"] = {"id": f"DI_a{n}", "title": title or f"task {n}",
                       "body": (f"Body of task {n}." + LINKS) if body is None else body}
    return it


def owner_body(name, rest="Work." + LINKS):
    return f"Owner: session {name} (box1, since today). Others read only.\n\n{rest}"


def board(items, **proj):
    p = {"id": "PVT_test1", "number": 3, "title": "Test Board", "owner": "tester",
         "public": False, "closed": False, "viewerCanUpdate": True, "fields": FIELDS, "items": items,
         "repos": ["tester/site", "Tester/Proj"]}
    p.update(proj)
    other = {"id": "PVT_other1", "number": 1, "title": "Private One", "owner": "tester",
             "fields": [dict(f, id=f["id"] + "o") for f in FIELDS],
             "items": [{"id": "PVTI_o1", "createdAt": "2026-01-01T00:00:00Z",
                        "draft": {"id": "DI_o1", "title": "other", "body": "not yours"},
                        "values": {"PVTF_ido": 1.0}}]}
    theirs = {"id": "PVT_their3", "number": 3, "title": "Test Board", "owner": "someone",
              "fields": FIELDS, "items": [item(900, 1)]}
    return {"viewer": "tester", "projects": [p, other, theirs], "faults": []}


def standard():
    return board([item(1, 1, "Done"), item(2, 2, "Done"),
                  item(3, 3, "In Progress", 1, owner_body("s-one")),
                  item(4, 4, "Todo", 2), item(5, 5, "Todo", 3)])


class Env:
    def __init__(self, state=None, cfg=None, repo_url="git@github.com:tester/proj.git"):
        self.dir = tempfile.mkdtemp(prefix="ghb-test.")
        self.home = os.path.join(self.dir, "home")
        self.cfgdir = os.path.join(self.home, ".config", "gh-board")
        os.makedirs(self.cfgdir, mode=0o700)
        self.fakebin = os.path.join(self.dir, "bin")
        os.makedirs(self.fakebin)
        os.symlink(FAKE, os.path.join(self.fakebin, "gh"))
        os.makedirs(os.path.join(self.dir, "ghcfg"))
        self.work = os.path.join(self.dir, "work")
        os.makedirs(self.work)
        if repo_url is not None:
            subprocess.run(["git", "init", "-q", self.work], check=True)
            subprocess.run(["git", "-C", self.work, "remote", "add", "origin", repo_url], check=True)
        self.state_path = os.path.join(self.dir, "state.json")
        self.set(state or standard())
        if cfg is not False:
            self.write_cfg("t", cfg or CFG)
        self.extra_env = {}

    def write_cfg(self, name, cfg, mode=0o600):
        path = os.path.join(self.cfgdir, f"{name}.json")
        with open(path, "w") as f:
            f.write(cfg if isinstance(cfg, str) else json.dumps(cfg))
        os.chmod(path, mode)
        return path

    def set(self, st):
        with open(self.state_path, "w") as f:
            json.dump(st, f)
        self.start = copy.deepcopy(st)

    def state(self):
        with open(self.state_path) as f:
            return json.load(f)

    def proj(self, pid="PVT_test1"):
        return next(p for p in self.state()["projects"] if p["id"] == pid)

    def it(self, pvti):
        return next(i for i in self.proj()["items"] if i["id"] == pvti)

    def fault(self, **f):
        st = self.state()
        st["faults"].append(f)
        with open(self.state_path, "w") as fh:
            json.dump(st, fh)

    def env(self):
        e = {"HOME": self.home, "PATH": f"{self.fakebin}:/usr/bin:/bin", "LANG": "C.UTF-8",
             "GH_CONFIG_DIR": os.path.join(self.dir, "ghcfg"),
             "GH_BOARD_BACKOFF": "0", "GH_BOARD_GH_TIMEOUT": "5", "GH_BOARD_LOCK_TIMEOUT": "10",
             "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        e.update(self.extra_env)
        return e

    def run(self, *args, stdin=None, cwd=None, timeout=90):
        p = subprocess.run([GHB, *args], input=(stdin or "").encode(), capture_output=True,
                           cwd=cwd or self.work, env=self.env(), timeout=timeout)
        return p.returncode, p.stdout.decode(), p.stderr.decode()

    def popen(self, *args):
        return subprocess.Popen([GHB, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=self.work, env=self.env())

    def file(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def calls(self):
        path = self.state_path + ".calls"
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(l) for l in f if l.strip()]

    def writes(self):
        return [c for c in self.calls() if c.get("op") == "Write"]

    def log(self):
        path = os.path.join(self.home, ".local", "state", "gh-board", "t.log")
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(l) for l in f]

    def guard(self):
        """What must hold after any test: no violation, the other Projects untouched."""
        st = self.state()
        problems = list(st.get("violations", []))
        for p0 in self.start["projects"]:
            if p0["id"] == "PVT_test1":
                continue
            p1 = next(p for p in st["projects"] if p["id"] == p0["id"])
            if p1 != p0:
                problems.append(f"Project {p0['id']} was changed")
        return problems

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class Fail(Exception):
    pass


def expect(cond, what):
    if not cond:
        raise Fail(what)


def expect_code(r, code, what=""):
    if r[0] != code:
        raise Fail(f"{what} exit {r[0]}, expected {code}\n  stdout: {r[1][-800:]}\n  stderr: {r[2][-800:]}")


TESTS = []


def test(name):
    def deco(fn):
        TESTS.append((name, fn))
        return fn
    return deco


def num(e, pvti):
    v = e.it(pvti)["values"].get("PVTF_id")
    return None if v is None else v


def body(e, pvti):
    return e.it(pvti)["draft"]["body"]


# ============================== config and scope ===========================================

@test("config: a config open to others (644) is refused, exit 2, no gh call")
def _(e):
    e.write_cfg("t", CFG, 0o644)
    r = e.run("list")
    expect_code(r, 2)
    expect("chmod 600" in r[2], "says chmod 600")
    expect(e.calls() == [], "no gh call")


@test("config: a config that is a link is refused, exit 2")
def _(e):
    real = e.file("real.json", json.dumps(CFG))
    os.chmod(real, 0o600)
    os.remove(os.path.join(e.cfgdir, "t.json"))
    os.symlink(real, os.path.join(e.cfgdir, "t.json"))
    r = e.run("list", "--board", "t")
    expect_code(r, 2)
    expect("link" in r[2], "says link")


@test("config: an unknown key, a missing key, a key twice, a bad id: each refused, exit 2")
def _(e):
    bad = [dict(CFG, extra=1), {k: v for k, v in CFG.items() if k != "id"},
           json.dumps(CFG)[:-1] + ', "owner": "x"}', dict(CFG, project="PVTI_x"),
           dict(CFG, order="PVTF_id"), dict(CFG, status=dict(CFG["status"], Done="o_todo")),
           dict(CFG, number=0), dict(CFG, number="3"), dict(CFG, repo="no-slash"),
           dict(CFG, status={k: v for k, v in CFG["status"].items() if k != "Done"}),
           dict(CFG, org=""), dict(CFG, org="bad_login"), dict(CFG, org=7), dict(CFG, org="a/b")]
    for i, c in enumerate(bad):
        e.write_cfg("t", c)
        r = e.run("list", "--board", "t")
        expect_code(r, 2, f"bad config {i}:")
    expect(e.calls() == [], "no gh call")


@test("config: a Project on the never list is a stop, exit 3, no gh call")
def _(e):
    p = e.file("never", "[1, 3]")
    os.replace(p, os.path.join(e.cfgdir, "never.json"))
    os.chmod(os.path.join(e.cfgdir, "never.json"), 0o600)
    r = e.run("list", "--board", "t")
    expect_code(r, 3)
    expect("never list" in r[2], "says never list")
    expect(e.calls() == [], "no gh call")


@test("scope: the board comes from this folder's repo (https remote too)")
def _(e):
    expect_code(e.run("list"), 0)
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin",
                    "https://github.com/Tester/proj.git"], check=True)
    expect_code(e.run("list"), 0, "https, other case:")


@test("scope: another repo's folder: no board found (exit 2); naming the board: stop (exit 3)")
def _(e):
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin",
                    "git@github.com:tester/other.git"], check=True)
    r = e.run("list")
    expect_code(r, 2)
    r = e.run("done", "4", "--board", "t")
    expect_code(r, 3)
    expect("bound to repo tester/proj" in r[2] and "run it in that repo" in r[2], f"says which repo: {r[2]}")
    expect("needs a person" not in r[2], "no --override given: no question for a person")
    expect(e.writes() == [] and e.calls() == [], "no gh call")


@test("scope: --override on another repo's board needs a 'y' typed on the terminal; then logged")
def _(e):
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin",
                    "git@github.com:tester/other.git"], check=True)
    for args in (("list",), ("show", "4"), ("done", "4")):
        r = e.run(*args, "--board", "t", "--override")   # a session: no terminal
        expect_code(r, 3, f"{args} without a terminal:")
        expect("needs a person" in r[2], f"says a person: {r[2]}")
    p = subprocess.run([GHB, "list", "--board", "t", "--override"], capture_output=True,
                       cwd=e.work, env=e.env(), input=b"y\n", start_new_session=True)
    expect(p.returncode == 3, f"'y' on stdin is not a terminal: exit {p.returncode}")
    expect(e.calls() == [], "no gh call before a person said y")
    code, out = _run_tty(e, ["done", "4", "--board", "t", "--override"], b"n\n")
    expect(code == 3 and e.calls() == [], f"'n': {code} {out}")
    code, out = _run_tty(e, ["done", "4", "--board", "t", "--override"], b"y\n")
    expect(code == 0, f"'y': {code} {out}")
    expect("--override used" in out, "warns")
    expect(e.it("PVTI_a4")["values"]["PVTSSF_st"] == "o_done", "done")
    expect(any(l["event"] == "override" and "repo scope" in l["what"] for l in e.log()), "logged")


@test("scope: a folder outside any git repo: refused, exit 2/3")
def _(e):
    plain = os.path.join(e.dir, "plain")
    os.makedirs(plain)
    p = subprocess.run([GHB, "list"], capture_output=True, cwd=plain, env=e.env())
    expect(p.returncode == 2, f"no board: exit {p.returncode}")
    p = subprocess.run([GHB, "list", "--board", "t"], capture_output=True, cwd=plain, env=e.env())
    expect(p.returncode == 3, f"named board: exit {p.returncode}")


@test("scope: two boards bound to one repo: refused as ambiguous, exit 2")
def _(e):
    e.write_cfg("u", CFG)
    r = e.run("list")
    expect_code(r, 2)
    expect("more than one board" in r[2], "says ambiguous")
    expect_code(e.run("list", "--board", "u"), 0, "naming one:")


@test("scope: a broken config is named when no board is found")
def _(e):
    e.write_cfg("t", dict(CFG, extra=1))
    r = e.run("list")
    expect_code(r, 2)
    expect("unknown extra" in r[2], "says why")


# ============================== project check ==============================================

@test("project check: a public Project: STOP message, exit 3, for reads and writes, no write")
def _(e):
    st = standard()
    st["projects"][0]["public"] = True
    e.set(st)
    for args in (["list"], ["show", "4"], ["done", "4"], ["check"], ["check", "--dry-run"],
                 ["add", "--title", "x", "--body-file", e.file("b", "b")]):
        r = e.run(*args)
        expect_code(r, 3, f"{args}:")
        expect("STOP: the Project is public; every draft is exposed" in r[2], f"{args}: STOP text")
    expect(e.writes() == [], "no write")


@test("project check: id, title or number not the config's: exit 3, no write")
def _(e):
    for change in ({"id": "PVT_x2"}, {"title": "Renamed"}, {"number": 4}):
        st = standard()
        st["projects"][0].update(change)
        e.set(st)
        r = e.run("done", "4")
        expect_code(r, 3, f"{change}:")
    expect(e.writes() == [], "no write")


@test("project check: the Project number is gone (GitHub: NOT_FOUND error): exit 3, not retried")
def _(e):
    st = standard()
    st["projects"][0]["number"] = 7
    e.set(st)
    for args in (["list"], ["done", "4"], ["done", "PVTI_a4"]):
        r = e.run(*args)
        expect_code(r, 3, f"{args}:")
        expect("has no Project 3" in r[2], r[2])
    expect(e.writes() == [], "no write")
    reads = [c for c in e.calls() if c["op"] != "Who"]
    expect(len(reads) == 3, f"{len(reads)} board reads: not retried")
    expect([c["op"] for c in e.calls()].count("Who") == 3, "one login read after each NOT_FOUND")


@test("project check: gh logged in as another user: exit 3 (their #3 never read as ours)")
def _(e):
    st = standard()
    st["viewer"] = "someone"
    e.set(st)
    r = e.run("list")
    expect_code(r, 3)
    expect("logged in as 'someone'" in r[2], "names the login")
    # An organization's board is seen by every member: the login check on the answer stops it.
    st = org_state()
    st["viewer"] = "someone"
    org_setup(e, st)
    for args in (("list",), ("done", "PVTI_a4")):
        r = e.run(*args)
        expect_code(r, 3, f"org board {args}:")
        expect("logged in as 'someone'" in r[2], f"org board: names the login: {r[2]}")
    expect(e.writes() == [], "no write")


@test("project check: a closed Project or no update right: reads ok, writes stop (exit 3)")
def _(e):
    for change in ({"closed": True}, {"viewerCanUpdate": False}):
        st = standard()
        st["projects"][0].update(change)
        e.set(st)
        expect_code(e.run("list"), 0, f"{change} list:")
        expect_code(e.run("done", "4"), 3, f"{change} done:")
        expect_code(e.run("check"), 3, f"{change} check:")
    expect(e.writes() == [], "no write")


@test("project check: the Project turns public between the read and the item check: stop")
def _(e):
    e.fault(op="ItemRead", mode="inject", inject={"set_public": {"project": "PVT_test1", "public": True}})
    r = e.run("done", "4")
    expect_code(r, 3)
    expect(e.writes() == [], "no write")


@test("project check: a Project not linked to the config's repo on GitHub: stop (exit 3), no write")
def _(e):
    for repos, what in (([], "linked to no repo"), (["tester/site"], "another repo only"),
                        (["tester/proj2", "other/proj"], "near names")):
        st = standard()
        st["projects"][0]["repos"] = repos
        e.set(st)
        for args in (("list",), ("show", "4"), ("done", "4"), ("check",)):
            r = e.run(*args)
            expect_code(r, 3, f"{what} {args}:")
            expect("not linked to repo tester/proj" in r[2], f"says why: {r[2]}")
        expect(e.writes() == [], f"{what}: no write")
    st = standard()
    st["projects"][0]["repos"] = [f"tester/r{i}" for i in range(100)] + ["tester/proj"]
    e.set(st)
    r = e.run("list")
    expect_code(r, 3, "over 100 linked repos (this one past the first 100):")
    expect("more than gh-board reads" in r[2], r[2])
    st["projects"][0]["repos"] = [f"tester/r{i}" for i in range(99)] + ["TESTER/PROJ"]
    e.set(st)
    expect_code(e.run("list"), 0, "100 linked, this one among them, other case:")


@test("project check: linked repositories missing or malformed in GitHub's answer: a stop reason")
def _(e):
    sys.path.insert(0, PLUGIN)
    try:
        from ghboard.board import link_problem
    finally:
        sys.path.remove(PLUGIN)
    for p in ({}, {"repositories": None}, {"repositories": {"nodes": []}},
              {"repositories": {"totalCount": 1}}, {"repositories": {"totalCount": "1", "nodes": []}}):
        expect(link_problem(p, "tester/proj", 3) and "no linked repositories" in link_problem(p, "tester/proj", 3),
               f"{p}: {link_problem(p, 'tester/proj', 3)}")
    good = {"repositories": {"totalCount": 1, "nodes": [{"nameWithOwner": "Tester/Proj"}]}}
    expect(link_problem(good, "tester/proj", 3) is None, "linked")
    bad = {"repositories": {"totalCount": 2, "nodes": [None, {"nameWithOwner": 7}]}}
    expect("not linked" in (link_problem(bad, "tester/proj", 3) or ""), "junk nodes")


# ============================== item check =================================================

@test("item check: an item of another Project (#1) by its PVTI id: exit 3, untouched")
def _(e):
    for args in (["done", "PVTI_o1"], ["order", "PVTI_o1", "5"], ["status", "PVTI_o1", "Todo"],
                 ["edit", "PVTI_o1", "--body-file", e.file("b", "x"), "--since", "0" * 64],
                 ["owner", "PVTI_o1", "--set", "me"]):
        r = e.run(*args)
        expect_code(r, 3, f"{args}:")
        expect("another Project" in r[2], f"{args}: says another Project")
    expect(e.writes() == [], "no write")


@test("item check: another user's item, an Issue item, an archived item: exit 3, no write")
def _(e):
    st = standard()
    st["projects"][0]["items"] += [item(6, 6, typ="ISSUE"), item(7, 7, archived=True)]
    e.set(st)
    for ref in ("PVTI_a900", "PVTI_a6", "PVTI_a7", "6", "7"):
        r = e.run("done", ref)
        expect_code(r, 3, f"{ref}:")
    expect(e.writes() == [], "no write")


@test("item check: an unknown PVTI id: exit 1, no write")
def _(e):
    r = e.run("done", "PVTI_nope")
    expect_code(r, 1)
    expect(e.writes() == [], "no write")


@test("ITEM: bad forms refused (exit 2): a DI_ id, #4, 0, item -1, text")
def _(e):
    for ref in ("DI_a4", "#4", "0", "item -1", "four", "PVTI_", "4 5"):
        expect_code(e.run("done", ref), 2, f"{ref!r}:")
    expect(e.calls() == [], "no gh call")


@test("ITEM: 'item 4', 'item4' and '4' all reach item 4")
def _(e):
    for ref in ("item 4", "item4", "4", "Item 4"):
        r = e.run("show", ref)
        expect_code(r, 0, f"{ref!r}:")
        expect(r[1].startswith("item 4  PVTI_a4"), f"{ref!r}: shows item 4")


@test("ITEM: an ID on two items: refused (run check), no write")
def _(e):
    st = standard()
    st["projects"][0]["items"].append(item(6, 4))
    e.set(st)
    r = e.run("done", "4")
    expect_code(r, 1)
    expect("check" in r[2], "says run check")
    expect(e.writes() == [], "no write")


@test("item over 50 field values: stops instead of misreading its ID")
def _(e):
    st = standard()
    st["projects"][0]["items"].append(item(6, 6, extra_values=60))
    e.set(st)
    r = e.run("list")
    expect_code(r, 1)
    expect("over 50 field values" in r[2], "says why")


# ============================== reads ======================================================

@test("list: by Status (In Progress, Todo, Done), then Order; every item")
def _(e):
    r = e.run("list")
    expect_code(r, 0)
    lines = r[1].splitlines()
    expect([l.split()[1] for l in lines] == ["3", "4", "5", "1", "2"], f"order: {lines}")
    expect(lines[0].split()[2:4] == ["In", "Progress"], "first is In Progress")


@test("list: 250 items over 3 pages, every one once")
def _(e):
    e.set(board([item(n, n, "Todo", n) for n in range(1, 251)]))
    r = e.run("list")
    expect_code(r, 0)
    nums = [int(l.split()[1]) for l in r[1].splitlines()]
    expect(sorted(nums) == list(range(1, 251)), f"got {len(nums)} items")
    expect(len([c for c in e.calls() if c["op"] == "BoardRead"]) == 3, "3 pages")


@test("list: archived items are read too (GitHub hides them by default)")
def _(e):
    st = standard()
    st["projects"][0]["items"].append(item(6, 6, "Done", archived=True))
    e.set(st)
    r = e.run("list")
    expect_code(r, 0)
    expect("[archived]" in r[1], "archived item listed")


@test("list/show: terminal escapes in a title or body are shown, not sent to the terminal")
def _(e):
    st = standard()
    st["projects"][0]["items"][3]["draft"]["title"] = "evil \x1b]0;pwned\x07 title \u202e"
    st["projects"][0]["items"][3]["draft"]["body"] = "body \x1b]52;c;aGk=\x07 end\n\tok"
    e.set(st)
    r = e.run("list")
    expect_code(r, 0)
    expect("\x1b" not in r[1] and "\x07" not in r[1] and "\u202e" not in r[1], repr(r[1]))
    expect("evil \\x1b]0;pwned\\x07 title \\u202e" in r[1], repr(r[1]))
    r = e.run("show", "4")
    expect("\x1b" not in r[1] and "\\x1b]52" in r[1] and "\n\tok" in r[1], repr(r[1]))


@test("ITEM by number: renumbered between resolve and the fresh read: refused, no write")
def _(e):
    e.fault(op="ItemRead", nth=1, mode="inject",
            inject={"set_value": {"item": "PVTI_a4", "field": "PVTF_id", "value": 9.0}})
    r = e.run("done", "4")
    expect_code(r, 1)
    expect("changed meanwhile" in r[2], r[2])
    expect(e.writes() == [], "no write")


@test("config: a board named never (the never list's file) is refused")
def _(e):
    expect_code(e.run("init", "never", "--number", "3", "--print"), 2, "init:")
    expect_code(e.run("list", "--board", "never"), 2, "list:")


@test("show: body, and body-sha256 that matches the body")
def _(e):
    r = e.run("show", "3")
    expect_code(r, 0)
    sha = re.search(r"body-sha256: ([0-9a-f]{64})", r[1]).group(1)
    expect(sha == hashlib.sha256(body(e, "PVTI_a3").encode()).hexdigest(), "sha matches")
    expect(r[1].endswith(body(e, "PVTI_a3") + "\n"), "prints the body")


@test("board changing between pages: read again; still changing: stop")
def _(e):
    e.set(board([item(n, n) for n in range(1, 151)]))
    # An item put first while page 2 is read: page 2 then repeats one item and misses one.
    e.fault(op="BoardRead", nth=2, mode="inject",
            inject={"add_item": {"project": "PVT_test1", "item": item(500, 500), "at": 0}})
    r = e.run("list")
    expect_code(r, 0, "one change:")
    expect(len([c for c in e.calls() if c["op"] == "BoardRead"]) == 4, "read twice (2 pages each)")
    expect(len(r[1].splitlines()) == 151, "all items after the re-read")
    e.set(board([item(n, n) for n in range(1, 151)]))   # counters start again
    for n in (2, 4, 6):   # page 2 of each of the 3 tries
        e.fault(op="BoardRead", nth=n, mode="inject",
                inject={"add_item": {"project": "PVT_test1", "item": item(600 + n, 600 + n), "at": 0}})
    r = e.run("list")
    expect_code(r, 1, "always changing:")
    expect("kept changing" in r[2], "says so")


# ============================== gh calls ===================================================

@test("gh: a read is retried after a 502 and works")
def _(e):
    e.fault(op="BoardRead", mode="502")
    r = e.run("list")
    expect_code(r, 0)
    expect(len([c for c in e.calls() if c["op"] == "BoardRead"]) == 2, "2 calls")


@test("gh: a read failing 4 times (502, garbage): exit 1 after 4 calls")
def _(e):
    e.fault(op="BoardRead", mode="502", times=2)
    e.fault(op="BoardRead", mode="garbage", times=2)
    r = e.run("list")
    expect_code(r, 1)
    expect(len(e.calls()) == 4, f"{len(e.calls())} calls")


@test("gh: a GraphQL refusal on a read is not retried")
def _(e):
    e.fault(op="BoardRead", mode="error")
    r = e.run("list")
    expect_code(r, 1)
    expect(len(e.calls()) == 1, "1 call")
    expect("fake refusal" in r[2], "shows GitHub's message")


@test("gh: a read that hangs is killed at the timeout and retried")
def _(e):
    e.extra_env["GH_BOARD_GH_TIMEOUT"] = "1"
    e.fault(op="BoardRead", mode="timeout")
    t = time.monotonic()
    r = e.run("list")
    expect_code(r, 0)
    expect(time.monotonic() - t < 20, "did not wait for the hang")


@test("gh: GH_DEBUG, DEBUG, GODEBUG, GH_HOST never reach gh; requests go on stdin")
def _(e):
    e.extra_env.update(GH_DEBUG="api", DEBUG="1", GODEBUG="http2debug=2", GH_HOST="evil.example",
                       GH_ENTERPRISE_TOKEN="x", GH_PAGER="less")
    expect_code(e.run("done", "4"), 0)
    expect(all(c["args"] == ["api", "graphql", "--input", "-"] for c in e.calls()), "args")


@test("gh: not installed: exit 1, clear message")
def _(e):
    only_git = os.path.join(e.dir, "only-git")
    os.makedirs(only_git)
    os.symlink(shutil.which("git"), os.path.join(only_git, "git"))
    e.extra_env["PATH"] = only_git
    r = e.run("list")
    expect_code(r, 1)
    expect("gh is not installed" in r[2], r[2])


@test("gh: a title starting with @ is stored as text (no file read)")
def _(e):
    r = e.run("add", "--title", "@/etc/hostname", "--body-file", e.file("b", "x"))
    expect_code(r, 0)
    expect(any(i["draft"]["title"] == "@/etc/hostname" for i in e.proj()["items"]), "literal title")


# ============================== add ========================================================

@test("add: ID = highest + 1, Status, Order, read back; prints item N and its id")
def _(e):
    r = e.run("add", "--title", "new work", "--body-file", e.file("b", "Do it." + LINKS),
              "--order", "4")
    expect_code(r, 0)
    m = re.fullmatch(r"item 6  (PVTI_\w+)\n", r[1])
    expect(m, f"output {r[1]!r}")
    it = e.it(m.group(1))
    expect(it["values"] == {"PVTF_id": 6.0, "PVTSSF_st": "o_todo", "PVTF_ord": 4.0}, f"{it['values']}")
    expect(it["draft"]["body"] == "Do it." + LINKS, "body")
    expect(len([w for w in e.writes() if "addProjectV2DraftIssue" in w["mutations"]]) == 1, "one add")


@test("add: next ID skips gaps, counts a broken ID (7.5) and archived items")
def _(e):
    e.set(board([item(1, 1), item(2, 3), item(3, 7.5, archived=False)]))
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect(r[1].startswith("item 8 "), f"broken 7.5 counts: {r[1]!r}")
    e.set(board([item(1, 1), item(2, 20, "Done", archived=True)]))
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect(r[1].startswith("item 21 "), f"archived 20 counts: {r[1]!r}")
    e.set(board([]))
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect(r[1].startswith("item 1 "), f"empty board: {r[1]!r}")


@test("add: In Progress needs --as and writes the Owner line itself")
def _(e):
    b = e.file("b", "Doing." + LINKS)
    expect_code(e.run("add", "--title", "a", "--body-file", b, "--status", "In Progress"), 2, "no --as:")
    r = e.run("add", "--title", "a", "--body-file", b, "--status", "In Progress", "--as", "me-1",
              "--machine", "box9", "--note", "since noon")
    expect_code(r, 0)
    pvti = r[1].split()[2]
    expect(body(e, pvti) == "Owner: session me-1 (box9, since noon). Others read only.\n\nDoing." + LINKS,
           repr(body(e, pvti)))
    expect(e.it(pvti)["values"]["PVTSSF_st"] == "o_prog", "In Progress")


@test("add: refused before any gh call: Owner line in body, bad title, big body, bad file, Done")
def _(e):
    cases = [
        ["--title", "a", "--body-file", e.file("b1", owner_body("x"))],
        ["--title", "", "--body-file", e.file("b2", "x")],
        ["--title", "a\tb", "--body-file", e.file("b3", "x")],
        ["--title", "x" * 257, "--body-file", e.file("b4", "x")],
        ["--title", "a", "--body-file", e.file("b5", "x" * 65001)],
        ["--title", "a", "--body-file", e.file("b6", "bad \x00 byte")],
        ["--title", "a", "--body-file", e.file("b7", "rtl \u202e trick")],
        ["--title", "a", "--body-file", os.path.join(e.dir, "missing")],
        ["--title", "a", "--body-file", e.file("b8", "x"), "--status", "Done"],
        ["--title", "a", "--body-file", e.file("b9", "x"), "--order", "0"],
        ["--title", "a", "--body-file", e.file("b10", "x"), "--status", "In Progress", "--as", "bad name"],
        ["--title", "a", "--body-file", e.file("b11", "x"), "--status", "In Progress", "--as", "me",
         "--note", "has (parens)"],
    ]
    with open(os.path.join(e.dir, "latin1"), "wb") as f:
        f.write(b"caf\xe9")
    cases.append(["--title", "a", "--body-file", os.path.join(e.dir, "latin1")])
    for c in cases:
        expect_code(e.run("add", *c), 2, f"{c[:2]} {c[-1][:20]!r}:")
    expect(e.calls() == [], "no gh call")


@test("add: a body of exactly 65,000 characters is accepted; CRLF is stored as LF")
def _(e):
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "y" * 65000))
    expect_code(r, 0)
    r = e.run("add", "--title", "b", "--body-file", e.file("c", "one\r\ntwo\r\n"))
    expect_code(r, 0)
    expect(body(e, r[1].split()[2]) == "one\ntwo\n", "LF")


@test("add: body from stdin (-)")
def _(e):
    r = e.run("add", "--title", "a", "--body-file", "-", stdin="from stdin" + LINKS)
    expect_code(r, 0)
    expect(body(e, r[1].split()[2]) == "from stdin" + LINKS, "body")


@test("add: a 502 and no item yet: exit 4 (it may still land), not retried")
def _(e):
    e.fault(op="Write:addProjectV2DraftIssue", mode="502")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect_code(r, 4)
    expect(len(e.proj()["items"]) == 5, "no item added")
    expect(len(e.writes()) == 1, "the add sent once")
    expect("may still land" in r[2], r[2])


@test("add: GitHub refuses the add (a GraphQL error): nothing added, exit 1")
def _(e):
    e.fault(op="Write:addProjectV2DraftIssue", mode="error")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect_code(r, 1)
    expect(len(e.proj()["items"]) == 5, "no item added")
    expect("nothing added" in r[2], r[2])


@test("add: the add lands after gh-board looked (502, late): exit 4; check then gives it an ID")
def _(e):
    e.fault(op="Write:addProjectV2DraftIssue", mode="502-late")
    r = e.run("add", "--title", "late", "--body-file", e.file("b", "x"))
    expect_code(r, 4)
    r = e.run("check")
    late = [i for i in e.proj()["items"] if i["draft"]["title"] == "late"]
    expect(len(late) == 1 and late[0]["values"].get("PVTF_id") == 6.0, f"{late}")


@test("add: any failure after the add landed is exit 4 (never 1: a rerun would duplicate)")
def _(e):
    for f in ({"op": "ItemRead", "nth": 1, "mode": "error"},
              {"op": "BoardRead", "nth": 2, "mode": "error"},
              {"op": "ItemRead", "nth": 3, "mode": "error"},
              {"op": "ItemRead", "nth": 1, "mode": "inject",
               "inject": {"set_public": {"project": "PVT_test1", "public": True}}}):
        e.set(standard())
        e.fault(**f)
        r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
        expect_code(r, 4, f"{f}:")
        expect("do not add it again" in r[2] or "run gh-board check" in r[2], r[2])


@test("add: a 502 after the add landed: the item is found, gets its ID, no second add")
def _(e):
    e.fault(op="Write:addProjectV2DraftIssue", mode="502-after")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"), "--order", "9")
    expect_code(r, 0)
    expect(r[1].startswith("item 6 "), r[1])
    expect(len(e.proj()["items"]) == 6, "one item added")
    new = e.it(r[1].split()[2])
    expect(new["values"] == {"PVTF_id": 6.0, "PVTSSF_st": "o_todo", "PVTF_ord": 9.0}, f"{new['values']}")
    expect(len([w for w in e.writes() if "addProjectV2DraftIssue" in w["mutations"]]) == 1, "one add")


@test("add: a hang on the add: killed, nothing found, nothing added twice")
def _(e):
    e.extra_env["GH_BOARD_GH_TIMEOUT"] = "1"
    e.fault(op="Write:addProjectV2DraftIssue", mode="timeout")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect_code(r, 4)
    expect(len(e.proj()["items"]) == 5, "nothing added")


@test("add: an older ID-less draft with the same title/body is not taken for the new one")
def _(e):
    st = standard()
    st["projects"][0]["items"].append(item(6, None, body="x", title="a"))
    e.set(st)
    e.fault(op="Write:addProjectV2DraftIssue", mode="error")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect_code(r, 1)
    expect(num(e, "PVTI_a6") is None, "old draft untouched")


@test("add: setting ID/Status fails after the add: exit 4, then check gives the item its ID")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="error")
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"))
    expect_code(r, 4)
    expect("check" in r[2], "says run check")
    new = [i for i in e.proj()["items"] if i["id"].startswith("PVTI_n")]
    expect(len(new) == 1 and "PVTF_id" not in new[0]["values"], "added without ID")
    r = e.run("check")
    expect(num(e, new[0]["id"]) == 6.0, "check gave ID 6")
    expect("no Status" in r[1], "check reports the missing Status")


@test("add: only part of ID/Status/Order lands: exit 4, says which")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="partial", k=1)
    r = e.run("add", "--title", "a", "--body-file", e.file("b", "x"), "--order", "2")
    expect_code(r, 4)
    expect("id" in r[2] and "status" in r[2], r[2])


@test("add: two adds at once on this machine: the lock queues them, IDs 6 and 7")
def _(e):
    st = e.state()
    st["delay"] = 0.15
    e.set(st)
    ps = [e.popen("add", "--title", f"p{n}", "--body-file", e.file(f"b{n}", f"x{n}")) for n in (1, 2)]
    outs = [p.communicate(timeout=120) for p in ps]
    expect(all(p.returncode == 0 for p in ps), f"{[o[1].decode() for o in outs]}")
    nums = sorted(num(e, i["id"]) for i in e.proj()["items"] if i["id"].startswith("PVTI_n"))
    expect(nums == [6.0, 7.0], f"IDs {nums}")
    expect(not any(b"fixed:" in o[0] for o in outs), "no ID taken twice (no renumber needed)")
    id_writes = [w for w in e.writes() for v in w["variables"].values() if v.get("fieldId") == "PVTF_id"]
    expect(len(id_writes) == 2, f"{len(id_writes)} ID writes")


@test("add: another machine takes the same ID meanwhile: the newer item is renumbered")
def _(e):
    # Right after our add is sent (the item check read), another machine's item 6 appears,
    # created before ours.
    other = item(0, 6, body="theirs")
    other["id"], other["draft"]["id"] = "PVTI_x6", "DI_x6"
    other["createdAt"] = "2026-11-26T11:00:00Z"
    e.fault(op="ItemRead", nth=1, mode="inject", inject={"add_item": {"project": "PVT_test1", "item": other}})
    r = e.run("add", "--title", "mine", "--body-file", e.file("b", "x"))
    expect_code(r, 0)
    expect(r[1].splitlines()[-1].startswith("item 7 "), f"ours renumbered: {r[1]!r}")
    expect("fixed: PVTI_n1001: ID 6 is also PVTI_x6" in r[1], "says what it fixed")
    expect(num(e, "PVTI_x6") == 6.0, "theirs keeps 6")


@test("lock: held by another gh-board longer than the timeout: exit 1, nothing done")
def _(e):
    import fcntl
    d = os.path.join(e.home, ".local", "state", "gh-board")
    os.makedirs(d, mode=0o700)
    fd = os.open(os.path.join(d, "t.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    e.extra_env["GH_BOARD_LOCK_TIMEOUT"] = "1"
    try:
        r = e.run("done", "4")
    finally:
        os.close(fd)
    expect_code(r, 1)
    expect("holds the lock" in r[2], r[2])
    expect(e.calls() == [], "no gh call")


@test("lock: the lock file as a link is refused")
def _(e):
    d = os.path.join(e.home, ".local", "state", "gh-board")
    os.makedirs(d, mode=0o700)
    os.symlink(os.path.join(e.dir, "elsewhere"), os.path.join(d, "t.lock"))
    r = e.run("done", "4")
    expect_code(r, 2)
    expect(not os.path.exists(os.path.join(e.dir, "elsewhere")), "nothing made at the target")


# ============================== done =======================================================

@test("done: Status Done, Order cleared, Owner line removed, in one write; read back")
def _(e):
    r = e.run("done", "3", "--as", "s-one")
    expect_code(r, 0)
    it = e.it("PVTI_a3")
    expect(it["values"] == {"PVTF_id": 3.0, "PVTSSF_st": "o_done"}, f"{it['values']}")
    expect(it["draft"]["body"] == "Work." + LINKS, repr(it["draft"]["body"]))
    expect(len(e.writes()) == 1, "one write")
    expect(e.writes()[0]["mutations"] == ["updateProjectV2DraftIssue", "updateProjectV2ItemFieldValue",
                                          "clearProjectV2ItemFieldValue"], f"{e.writes()[0]['mutations']}")


@test("done: an item owned by another session: refused, exit 1, no write")
def _(e):
    for extra in ([], ["--as", "s-two"]):
        r = e.run("done", "3", *extra)
        expect_code(r, 1, f"{extra}:")
        expect("owned by session s-one" in r[2], r[2])
    expect(e.writes() == [], "no write")
    expect(e.it("PVTI_a3")["values"]["PVTSSF_st"] == "o_prog", "unchanged")


@test("done: --override passes the owner check, warns, and logs it")
def _(e):
    r = e.run("done", "3", "--override")
    expect_code(r, 0)
    expect("--override used" in r[2], "warns")
    expect(any(l["event"] == "override" and "owner check" in l["what"] for l in e.log()), "logged")


@test("done: --not-needed puts the reason first; a second done changes nothing")
def _(e):
    r = e.run("done", "4", "--not-needed", "covered by item 5")
    expect_code(r, 0)
    expect(body(e, "PVTI_a4").startswith("Not needed: covered by item 5\n\nBody of task 4."), body(e, "PVTI_a4"))
    n = len(e.writes())
    r = e.run("done", "4", "--not-needed", "covered by item 5")
    expect_code(r, 0)
    expect("already Done" in r[1], r[1])
    expect(len(e.writes()) == n, "no second write")


@test("done: only part lands (body, not Status): exit 4; running it again finishes")
def _(e):
    e.fault(op="Write:updateProjectV2DraftIssue", mode="partial", k=1)
    r = e.run("done", "3", "--as", "s-one")
    expect_code(r, 4)
    expect("only part" in r[2], r[2])
    r = e.run("done", "3", "--as", "s-one")
    expect_code(r, 0, "second run:")
    expect(e.it("PVTI_a3")["values"]["PVTSSF_st"] == "o_done", "Done")


@test("done: a write that fails with nothing changed: exit 1 (not 4), says so")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="error")
    r = e.run("done", "4")
    expect_code(r, 1)
    expect("nothing changed" in r[2], r[2])


@test("order/done: a 502 or timeout and nothing shows yet: exit 4 (may still land), not 1")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="502")
    r = e.run("order", "4", "7")
    expect_code(r, 4, "502:")
    expect("may still land" in r[2], r[2])
    e.extra_env["GH_BOARD_GH_TIMEOUT"] = "1"
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="timeout")
    expect_code(e.run("order", "4", "7"), 4, "timeout:")
    expect(len(e.writes()) == 2, "each sent once")


@test("done: a 502 after the write landed: ok (read back shows it), warns")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="502-after")
    r = e.run("done", "4")
    expect_code(r, 0)
    expect("read back shows every change" in r[2], r[2])
    expect(len(e.writes()) == 1, "not retried")


@test("done: GitHub answers ok but changes nothing: exit 4, not success")
def _(e):
    e.fault(op="Write:updateProjectV2ItemFieldValue", mode="silent")
    r = e.run("done", "4")
    expect_code(r, 4)
    expect("only part" in r[2], r[2])


@test("done: the read back fails: exit 4 (outcome unknown)")
def _(e):
    e.fault(op="ItemRead", nth=2, mode="error")
    r = e.run("done", "4")
    expect_code(r, 4)
    expect("outcome unknown" in r[2], r[2])


@test("done: a body changed by its owner meanwhile is re-read, not overwritten with old text")
def _(e):
    # The owner adds a link between list and the fresh item read: done must use the fresh body.
    e.fault(op="ItemRead", nth=1, mode="inject",
            inject={"set_body": {"item": "PVTI_a4", "body": "Body of task 4.\n\nLinks:\n- commit: abc"}})
    r = e.run("done", "4")
    expect_code(r, 0)
    expect("commit: abc" in body(e, "PVTI_a4"), body(e, "PVTI_a4"))


# ============================== status / order / owner =====================================

@test("status: Todo -> In Progress needs --as; writes the Owner line")
def _(e):
    expect_code(e.run("status", "4", "In Progress"), 2, "no --as:")
    r = e.run("status", "4", "In Progress", "--as", "me", "--machine", "m1")
    expect_code(r, 0)
    expect(body(e, "PVTI_a4").startswith("Owner: session me (m1). Others read only.\n\nBody of task 4."),
           body(e, "PVTI_a4"))
    expect(e.it("PVTI_a4")["values"]["PVTSSF_st"] == "o_prog", "In Progress")


@test("status: Done is refused (use done); an unknown status is refused")
def _(e):
    expect_code(e.run("status", "4", "Done"), 2, "Done:")
    expect_code(e.run("status", "4", "Doing"), 2, "Doing:")
    expect(e.calls() == [], "no gh call")


@test("status: the owner sets Todo: Owner line removed; another session cannot")
def _(e):
    expect_code(e.run("status", "3", "Todo", "--as", "x"), 1, "other:")
    expect_code(e.run("status", "3", "In Progress", "--as", "x"), 1, "other takes it:")
    r = e.run("status", "3", "Todo", "--as", "s-one")
    expect_code(r, 0)
    expect(body(e, "PVTI_a3") == "Work." + LINKS, body(e, "PVTI_a3"))


@test("status: already so: no write")
def _(e):
    r = e.run("status", "3", "In Progress", "--as", "s-one")
    expect_code(r, 0)
    expect(e.writes() == [], "no write")


@test("order: set and clear; on a Done item refused; 0 refused; owner check")
def _(e):
    expect_code(e.run("order", "4", "7"), 0, "set:")
    expect(e.it("PVTI_a4")["values"]["PVTF_ord"] == 7.0, "7")
    expect_code(e.run("order", "4", "--clear"), 0, "clear:")
    expect("PVTF_ord" not in e.it("PVTI_a4")["values"], "cleared")
    expect_code(e.run("order", "1", "2"), 1, "Done item:")
    expect_code(e.run("order", "4", "0"), 2, "zero:")
    expect_code(e.run("order", "3", "5"), 1, "owned by another:")
    expect_code(e.run("order", "3", "5", "--as", "s-one"), 0, "owner:")


@test("owner: --set on an ownerless In Progress item; refused on Todo or when owned")
def _(e):
    st = standard()
    st["projects"][0]["items"].append(item(6, 6, "In Progress", body="Free." + LINKS))
    e.set(st)
    expect_code(e.run("owner", "4", "--set", "me"), 1, "Todo:")
    expect_code(e.run("owner", "3", "--set", "me"), 1, "owned:")
    expect_code(e.run("owner", "6", "--set", "me", "--as", "you"), 2, "--set not --as:")
    r = e.run("owner", "6", "--set", "me", "--machine", "m2")
    expect_code(r, 0)
    expect(body(e, "PVTI_a6").startswith("Owner: session me (m2). Others read only."), body(e, "PVTI_a6"))


@test("owner: --hand-to by the owner only; --clear by the owner only")
def _(e):
    expect_code(e.run("owner", "3", "--hand-to", "s-two", "--as", "x"), 1, "not owner hands:")
    r = e.run("owner", "3", "--hand-to", "s-two", "--as", "s-one", "--machine", "m3")
    expect_code(r, 0)
    expect(body(e, "PVTI_a3").startswith("Owner: session s-two (m3)."), body(e, "PVTI_a3"))
    expect_code(e.run("owner", "3", "--clear", "--as", "s-one"), 1, "old owner clears:")
    expect_code(e.run("owner", "3", "--clear", "--as", "s-two"), 0, "new owner clears:")
    expect(body(e, "PVTI_a3") == "Work." + LINKS, body(e, "PVTI_a3"))


@test("owner: a malformed Owner line blocks writes (a person clears it with --override)")
def _(e):
    st = standard()
    st["projects"][0]["items"][2]["draft"]["body"] = "Owner: someone, sometime\n\nWork."
    e.set(st)
    expect_code(e.run("done", "3", "--as", "someone"), 1, "done:")
    expect_code(e.run("owner", "3", "--clear", "--override"), 0, "a person clears:")
    expect(body(e, "PVTI_a3") == "Work.", body(e, "PVTI_a3"))


@test("owner: a second Owner: line cannot be planted (edit, add) or promoted (done, status, owner)")
def _(e):
    cur = body(e, "PVTI_a3")
    planted = cur + "\nOwner: session s-two (box2). Others read only."
    r = e.run("edit", "3", "--body-file", e.file("b", planted), "--since", _sha(cur), "--as", "s-one")
    expect_code(r, 1, "edit:")
    expect("after the first line" in r[2], r[2])
    expect_code(e.run("add", "--title", "a", "--body-file", e.file("c", "x\n" + owner_body("z"))), 2, "add:")
    st = standard()
    st["projects"][0]["items"][2]["draft"]["body"] = planted   # put there in the web page
    e.set(st)
    for args in (["done", "3"], ["status", "3", "Todo"], ["owner", "3", "--clear"]):
        r = e.run(*args, "--as", "s-one")
        expect_code(r, 1, f"{args}:")
    expect(body(e, "PVTI_a3") == planted, "unchanged")
    r = e.run("check")
    expect("Owner: line after the first line" in r[1], r[1])


@test("owner: a CRLF body (web page) keeps its Owner line valid; done strips it cleanly")
def _(e):
    st = standard()
    st["projects"][0]["items"][2]["draft"]["body"] = owner_body("s-one").replace("\n", "\r\n")
    e.set(st)
    expect_code(e.run("order", "3", "4", "--as", "s-one"), 0, "owner writes:")
    expect_code(e.run("order", "3", "5", "--as", "x"), 1, "other refused:")
    expect_code(e.run("done", "3", "--as", "s-one"), 0, "done:")
    expect(body(e, "PVTI_a3") == "Work.\n\nLinks:\n- none yet", repr(body(e, "PVTI_a3")))


@test("owner: control or bidi characters: --note refused (exit 2); a body on GitHub with one: "
      "clean refusal, no traceback")
def _(e):
    for note in ("tab\there", "bidi \u202e x", "esc \x1b x"):
        expect_code(e.run("status", "4", "In Progress", "--as", "me", "--note", note), 2, f"{note!r}:")
    st = standard()
    st["projects"][0]["items"][3]["draft"]["body"] = "pasted \x1b[31m red"
    e.set(st)
    r = e.run("done", "4", "--not-needed", "dup")
    expect_code(r, 1)
    expect("Traceback" not in r[2] and "not written" in r[2], r[2])
    expect(e.writes() == [], "no write")


@test("owner: exactly one of --set/--clear/--hand-to")
def _(e):
    expect_code(e.run("owner", "3"), 2, "none:")
    expect_code(e.run("owner", "3", "--clear", "--set", "a"), 2, "two:")


# ============================== edit =======================================================

def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@test("edit: unchanged since read: replaced, read back")
def _(e):
    new = "New text." + LINKS
    r = e.run("edit", "4", "--body-file", e.file("b", new), "--since", _sha(body(e, "PVTI_a4")))
    expect_code(r, 0)
    expect(body(e, "PVTI_a4") == new, "replaced")


@test("edit: changed since read: refused, both shown, nothing written")
def _(e):
    old = _sha(body(e, "PVTI_a4"))
    e.fault(op="ItemRead", nth=1, mode="inject",
            inject={"set_body": {"item": "PVTI_a4", "body": "Someone else's text."}})
    r = e.run("edit", "4", "--body-file", e.file("b", "Mine."), "--since", old)
    expect_code(r, 1)
    expect("-Someone else's text." in r[2] and "+Mine." in r[2], r[2])
    expect(body(e, "PVTI_a4") == "Someone else's text.", "not overwritten")
    expect(e.writes() == [], "no write")


@test("edit: the Owner line cannot be changed or dropped by edit; the owner keeps it")
def _(e):
    cur = body(e, "PVTI_a3")
    expect_code(e.run("edit", "3", "--body-file", e.file("b", "No owner."), "--since", _sha(cur),
                      "--as", "s-one"), 1, "drop:")
    expect_code(e.run("edit", "4", "--body-file", e.file("c", owner_body("me")), "--since",
                      _sha(body(e, "PVTI_a4"))), 1, "add:")
    keep = cur.replace("Work.", "Work, more.")
    expect_code(e.run("edit", "3", "--body-file", e.file("d", keep), "--since", _sha(cur)), 1,
                "not owner:")
    expect_code(e.run("edit", "3", "--body-file", e.file("d", keep), "--since", _sha(cur),
                      "--as", "s-one"), 0, "owner:")
    expect(body(e, "PVTI_a3") == keep, "kept the line")


@test("edit: --since malformed: exit 2; a Done item's links can be edited")
def _(e):
    expect_code(e.run("edit", "1", "--body-file", e.file("b", "x"), "--since", "abc"), 2, "short:")
    new = body(e, "PVTI_a1") + "\n- release: v1"
    expect_code(e.run("edit", "1", "--body-file", e.file("c", new), "--since",
                      _sha(body(e, "PVTI_a1"))), 0, "Done item:")


# ============================== note =======================================================

_NOTE_HDR = re.compile(r"Note \d{4}-\d{2}-\d{2} \(session ([A-Za-z0-9._-]+)\):")


def _cut_note(new, old):
    """new without one inserted part: the result must be old (every old byte kept, in order)."""
    i = 0
    while i < len(old) and i < len(new) and old[i] == new[i]:
        i += 1
    tail = len(old) - i
    return new[:i] + (new[len(new) - tail:] if tail else ""), new[i:len(new) - tail]


@test("note: added above the Links: line; the old body byte-identical; read back")
def _(e):
    old = body(e, "PVTI_a4")
    r = e.run("note", "4", "--body-file", e.file("n", "Closed: done in abc1234.\n"), "--as", "me")
    expect_code(r, 0)
    new = body(e, "PVTI_a4")
    kept, added = _cut_note(new, old)
    expect(kept == old and _sha(kept) == _sha(old), "old body kept")
    expect(re.fullmatch(r"Note \d{4}-\d{2}-\d{2} \(session me\):\nClosed: done in abc1234\.\n\n",
                        added), repr(added))
    expect(new.endswith("\n\nLinks:\n- none yet"), "Links: still last")
    expect(f"body-sha256 {_sha(new)}" in r[1], r[1])
    expect(len(e.writes()) == 1, "one write")


@test("note: a CRLF body keeps every byte (Owner line too); the note uses CRLF; owner only")
def _(e):
    old = ("Owner: session s-one (box1, since today). Others read only.\r\n\r\nWork.\r\n\r\n"
           "Links:\r\n- a\r\n")
    st = standard()
    st["projects"][0]["items"][2]["draft"]["body"] = old
    e.set(st)
    expect_code(e.run("note", "3", "--body-file", e.file("n", "x"), "--as", "other"), 1, "other:")
    expect(e.writes() == [], "no write")
    expect_code(e.run("note", "3", "--body-file", e.file("n", "two\nlines"), "--as", "s-one"), 0)
    new = body(e, "PVTI_a3")
    kept, added = _cut_note(new, old)
    expect(kept == old, repr(new))
    expect(re.fullmatch(r"Note \S+ \(session s-one\):\r\ntwo\r\nlines\r\n\r\n", added), repr(added))


@test("note: no Links: line: at the end; the last Links: line when there are two")
def _(e):
    st = standard()
    st["projects"][0]["items"][3]["draft"]["body"] = "No links here."
    st["projects"][0]["items"][4]["draft"]["body"] = "Links: a\nmore\nLinks: b"
    e.set(st)
    expect_code(e.run("note", "4", "--body-file", e.file("n", "n4"), "--as", "me"), 0, "4:")
    expect(re.fullmatch(r"No links here\.\n\nNote \S+ \(session me\):\nn4", body(e, "PVTI_a4")),
           repr(body(e, "PVTI_a4")))
    expect_code(e.run("note", "5", "--body-file", e.file("n", "n5"), "--as", "me"), 0, "5:")
    expect(re.fullmatch(r"Links: a\nmore\n\nNote \S+ \(session me\):\nn5\n\nLinks: b",
                        body(e, "PVTI_a5")), repr(body(e, "PVTI_a5")))


@test("note: Owner:, Links:, a note header, empty: refused (exit 1), nothing sent")
def _(e):
    for text in ("ok\nOwner: session me (x). Others read only.", "Owner: me", "see\nLinks: x",
                 "Note 2026-01-01 (session me):", "", "\n  \n\n"):
        r = e.run("note", "4", "--body-file", e.file("n", text), "--as", "me")
        expect_code(r, 1, f"{text!r}:")
        expect("note not written" in r[2], r[2])
    expect(e.calls() == [], "no gh call at all")


@test("note: control or bidi characters: refused (exit 2), nothing sent")
def _(e):
    for text in ("a\x1b]0;x\x07", "a\u202eb", "a\rb", "a\u2028b"):
        r = e.run("note", "4", "--body-file", e.file("n", text), "--as", "me")
        expect_code(r, 2, f"{text!r}:")
    expect(e.calls() == [], "no gh call at all")


@test("note: over 65,000 characters: refused with the characters left; at the limit: written")
def _(e):
    old = "x" * 60000 + LINKS
    st = standard()
    st["projects"][0]["items"][3]["draft"]["body"] = old
    e.set(st)
    room = 65000 - (len(old) + len("Note 2026-01-01 (session me):") + 3)
    r = e.run("note", "4", "--body-file", e.file("n", "y" * (room + 1)), "--as", "me")
    expect_code(r, 1, "over:")
    expect(f"{room} characters are left for the note" in r[2], r[2])
    expect(e.writes() == [], "no write")
    expect_code(e.run("note", "4", "--body-file", e.file("n", "y" * room), "--as", "me"), 0,
                "at the limit:")
    expect(len(body(e, "PVTI_a4")) == 65000, str(len(body(e, "PVTI_a4"))))


@test("note: the same note again: already there, exit 0, no write; another session's: added")
def _(e):
    f = e.file("n", "Closed.\n")
    expect_code(e.run("note", "4", "--body-file", f, "--as", "me"), 0, "first:")
    once = body(e, "PVTI_a4")
    r = e.run("note", "4", "--body-file", f, "--as", "me")
    expect_code(r, 0, "again:")
    expect("already there" in r[1], r[1])
    expect(len(e.writes()) == 1 and body(e, "PVTI_a4") == once, "no second write")
    expect_code(e.run("note", "4", "--body-file", f, "--as", "other"), 0, "other:")
    expect(len(_NOTE_HDR.findall(body(e, "PVTI_a4"))) == 2, body(e, "PVTI_a4"))


@test("note: no answer on the write (502): exit 4; a rerun after a late landing: already there")
def _(e):
    f = e.file("n", "Closed.")
    e.fault(op="Write:updateProjectV2DraftIssue", mode="502")
    expect_code(e.run("note", "4", "--body-file", f, "--as", "me"), 4, "502:")
    e.set(standard())
    e.fault(op="Write:updateProjectV2DraftIssue", mode="502-late")
    expect_code(e.run("note", "4", "--body-file", f, "--as", "me"), 4, "502-late:")
    r = e.run("note", "4", "--body-file", f, "--as", "me")
    expect_code(r, 0, "rerun:")
    expect("already there" in r[1], r[1])
    expect(len(_NOTE_HDR.findall(body(e, "PVTI_a4"))) == 1, "one note")


@test("note: the read back does not show the note: exit 4")
def _(e):
    e.fault(op="ItemRead", nth=2, mode="inject",
            inject={"set_body": {"item": "PVTI_a4", "body": "Someone else's text."}})
    r = e.run("note", "4", "--body-file", e.file("n", "Closed."), "--as", "me")
    expect_code(r, 4)


@test("note: --since: refused if the body changed since read, nothing written; malformed: exit 2")
def _(e):
    old = _sha(body(e, "PVTI_a4"))
    expect_code(e.run("note", "4", "--body-file", e.file("n", "x"), "--as", "me", "--since",
                      "abc"), 2, "malformed:")
    e.fault(op="ItemRead", nth=1, mode="inject",
            inject={"set_body": {"item": "PVTI_a4", "body": "Someone else's text."}})
    r = e.run("note", "4", "--body-file", e.file("n", "x"), "--as", "me", "--since", old)
    expect_code(r, 1, "changed:")
    expect("changed since you read it" in r[2], r[2])
    expect(e.writes() == [], "no write")
    expect_code(e.run("note", "4", "--body-file", e.file("n", "x"), "--as", "me", "--since",
                      _sha(body(e, "PVTI_a4"))), 0, "unchanged:")


@test("note: another Project's item, an Issue item, an archived item: exit 3, no write")
def _(e):
    st = standard()
    st["projects"][0]["items"] += [item(6, 6, typ="ISSUE"), item(7, 7, archived=True)]
    e.set(st)
    for ref in ("PVTI_o1", "PVTI_a900", "PVTI_a6", "PVTI_a7", "6", "7"):
        expect_code(e.run("note", ref, "--body-file", e.file("n", "x"), "--as", "me"), 3,
                    f"{ref}:")
    expect(e.writes() == [], "no write")


@test("note: --as is required (exit 2, no gh call); Todo and Done items take any session's note")
def _(e):
    expect_code(e.run("note", "4", "--body-file", e.file("n", "x")), 2, "no --as:")
    expect(e.calls() == [], "no gh call")
    expect_code(e.run("note", "1", "--body-file", e.file("n", "x"), "--as", "me"), 0, "Done:")
    expect(e.it("PVTI_a1")["values"]["PVTSSF_st"] == ST["Done"], "still Done")


@test("note: the audit log has the write (purpose note) and its result, once")
def _(e):
    expect_code(e.run("note", "4", "--body-file", e.file("n", "x"), "--as", "me"), 0)
    expect_code(e.run("note", "4", "--body-file", e.file("n", "x"), "--as", "me"), 0, "again:")
    log = e.log()
    w = [l for l in log if l.get("event") == "write" and l.get("purpose") == "note"]
    res = [l for l in log if l.get("event") == "result"]
    expect(len(w) == 1 and len(res) == 1 and res[0].get("outcome") == "ok", json.dumps(log))
    expect(w[0].get("session") == "me", json.dumps(w[0]))


@test("note: rules.with_note keeps every byte of any body (unit)")
def _(e):
    bodies = ["", "a", "a\n", "a\n\n", "Links: x", "x\r\nLinks: y", "a\r\n\r\nLinks:\r\n- b\r\n",
              "Owner: session me (b). Others read only.\n\nw\n\nLinks:\n- a\nLinks: b",
              "a\nb\r\nLinks: c", "\n\n\nLinks:"]
    code = ("bodies = json.loads(%r)\n"
            "bad = []\n"
            "for b in bodies:\n"
            "    n = rules.with_note(b, 'me', '2026-01-02', 'x\\ny')\n"
            "    i = next((k for k in range(len(b)) if n[k] != b[k]), len(b))\n"
            "    t = len(b) - i\n"
            "    if n[:i] + (n[len(n) - t:] if t else '') != b or not rules.note_present(n, 'me', 'x\\ny'):\n"
            "        bad.append(b)\n"
            "    if rules.note_present(b, 'me', 'x\\ny'):\n"
            "        bad.append('present before: ' + b)\n"
            "print('bad', json.dumps(bad))\n") % json.dumps(bodies)
    r = _unit(code)
    expect(r == "bad []", r)


@test("note: guarded_write's exact body counts CRLF as two characters (unit)")
def _(e):
    r = _unit("print(tries(item(), {'body': 'a\\r\\n' * 21667}, exact_body=True))")
    expect(r.startswith("refused: ") and "65001 characters" in r, r)


# ============================== done --note-file ===========================================

@test("done --note-file: one write: Owner line gone, note above Links:, Done, Order cleared")
def _(e):
    old = body(e, "PVTI_a3")
    r = e.run("done", "3", "--note-file", e.file("n", "Closed in abc."), "--as", "s-one")
    expect_code(r, 0)
    expect("note added" in r[1], r[1])
    new = body(e, "PVTI_a3")
    kept, added = _cut_note(new, old.split("\n\n", 1)[1])
    expect(kept == old.split("\n\n", 1)[1], repr(new))
    expect(re.fullmatch(r"Note \S+ \(session s-one\):\nClosed in abc\.\n\n", added), repr(added))
    v = e.it("PVTI_a3")["values"]
    expect(v["PVTSSF_st"] == ST["Done"] and "PVTF_ord" not in v, f"{v}")
    expect(len(e.writes()) == 1, f"{len(e.writes())} writes")


@test("done --note-file: another session's item refused; CRLF kept; --not-needed too; again: no write")
def _(e):
    expect_code(e.run("done", "3", "--note-file", e.file("n", "x"), "--as", "other"), 1, "other:")
    expect_code(e.run("done", "3", "--note-file", e.file("n", "x")), 2, "no --as:")
    expect(e.writes() == [], "no write")
    st = standard()
    st["projects"][0]["items"][3]["draft"]["body"] = "Body.\r\n\r\nLinks:\r\n- a"
    e.set(st)
    r = e.run("done", "4", "--note-file", e.file("n", "why"), "--not-needed", "dup of 5",
              "--as", "me")
    expect_code(r, 0)
    expect(re.fullmatch(r"Not needed: dup of 5\r\n\r\nBody\.\r\n\r\nNote \S+ \(session me\):"
                        r"\r\nwhy\r\n\r\nLinks:\r\n- a", body(e, "PVTI_a4")), repr(body(e, "PVTI_a4")))
    n = len(e.writes())
    r = e.run("done", "4", "--note-file", e.file("n", "why"), "--not-needed", "dup of 5",
              "--as", "me")
    expect_code(r, 0, "again:")
    expect("already Done" in r[1] and len(e.writes()) == n, r[1])


@test("done --note-file: a bad note is refused before anything is read")
def _(e):
    r = e.run("done", "3", "--note-file", e.file("n", "Owner: x"), "--as", "s-one")
    expect_code(r, 1)
    expect(e.calls() == [], "no gh call")
    expect(e.it("PVTI_a3")["values"]["PVTSSF_st"] == ST["In Progress"], "not Done")


# ============================== privacy scan ===============================================
# The planted leaks are put together at run time, so this file does not hold one itself.

NODE = "PVTI" + "_lAHOabcdefghijk1"        # a board node id of the real length
NODE2 = "PVTI" + "_lAHOzyxwvutsrqp9"
PNAME = "zorb" + "lax"                     # a made-up private name


def names_list(e, where="gh-board", text=None, mode=0o600):
    """Write a private-names list: where is gh-board, devproc (in HOME) or repo (privacy-local)."""
    if where == "repo":
        path = os.path.join(e.work, ".git", "privacy-local")
    else:
        d = os.path.join(e.home, ".config", where)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "private-names")
    with open(path, "w") as f:
        f.write(PNAME + "\n" if text is None else text)
    os.chmod(path, mode)
    return path


def refused_privately(r, *wants, planted=(NODE, NODE2, PNAME)):
    """Exit 1, the privacy refusal, each wanted place/rule shown, and no planted text anywhere."""
    expect_code(r, 1)
    expect("privacy: refused, nothing sent" in r[2], r[2])
    for w in wants:
        expect(w in r[2], f"{w!r} not in: {r[2]}")
    both = (r[1] + r[2]).lower()
    for p in planted:
        expect(p.lower() not in both, f"the planted text is shown: {r[2]}")


@test("privacy: add: a node id or private name in the title, body file, stdin body or Owner "
      "--note: refused (exit 1), no gh call, rule and place shown, never the text")
def _(e):
    names_list(e)
    f = e.file("b", "Line one.\nsee " + PNAME.capitalize() + " here" + LINKS)
    clean = e.file("c", "Clean." + LINKS)
    cases = [
        (["add", "--title", f"fix {NODE}", "--body-file", clean], None,
         ["title, column 5 (21 characters): rule board-node-id"]),
        (["add", "--title", "t", "--body-file", f], None,
         ["body line 2, column 5 (7 characters): rule private-name"]),
        (["add", "--title", "t", "--body-file", "-"], f"a\nb\n{NODE}\n" + LINKS,
         ["body line 3, column 1 (21 characters): rule board-node-id"]),
        (["add", "--title", "t", "--body-file", clean, "--status", "In Progress", "--as", "me",
          "--note", f"on {PNAME}"], None, ["--note, column 4 (7 characters): rule private-name"]),
    ]
    for args, stdin, wants in cases:
        r = e.run(*args, stdin=stdin)
        refused_privately(r, *wants)
        expect(e.calls() == [], f"{args}: no gh call: {e.calls()}")
    expect_code(e.run("add", "--title", "t", "--body-file", clean), 0, "clean:")
    expect(len(e.writes()) >= 1, "a clean add writes as before")


@test("privacy: note (file, stdin), done --note-file, done --not-needed, status/owner --note: "
      "a planted hit refused (exit 1), nothing written")
def _(e):
    names_list(e)
    before = {i["id"]: copy.deepcopy(i) for i in e.proj()["items"]}
    n = e.file("n", f"Closed.\nSee {NODE}.\n")
    cases = [
        (["note", "4", "--body-file", n, "--as", "me"], None, "note line 2, column 5"),
        (["note", "4", "--body-file", "-", "--as", "me"], f"x {PNAME}\n", "note line 1, column 3"),
        (["done", "4", "--note-file", n, "--as", "me"], None, "note line 2, column 5"),
        (["done", "4", "--not-needed", f"dup of {PNAME}"], None, "--not-needed, column 8"),
        (["status", "4", "In Progress", "--as", "me", "--note", PNAME], None, "--note, column 1"),
        (["owner", "3", "--hand-to", "x", "--as", "s-one", "--note", f"for {NODE}"], None,
         "--note, column 5"),
    ]
    for args, stdin, want in cases:
        refused_privately(e.run(*args, stdin=stdin), want)
        expect(e.writes() == [], f"{args}: nothing written")
    expect({i["id"]: i for i in e.proj()["items"]} == before, "the board is as it was")
    expect_code(e.run("note", "4", "--body-file", e.file("ok", "Clean note.\n"), "--as", "me"), 0,
                "clean note:")


@test("privacy: edit: a new or changed line with a hit refused (its line shown); a hit already "
      "on the board in a kept line lets an edit of another line through")
def _(e):
    names_list(e)
    st = standard()
    st["projects"][0]["items"][3]["draft"]["body"] = f"Old {NODE} line.\nKeep." + LINKS
    e.set(st)
    cur = body(e, "PVTI_a4")
    r = e.run("edit", "4", "--body-file", e.file("b", cur.replace("Keep.", "Kept.")),
              "--since", _sha(cur))
    expect_code(r, 0, "a kept old hit:")
    cur = body(e, "PVTI_a4")
    w = len(e.writes())
    r = e.run("edit", "4", "--body-file", e.file("c", cur.replace("Kept.", f"Kept.\nnew {PNAME}")),
              "--since", _sha(cur))
    refused_privately(r, "body line 3, column 5 (7 characters): rule private-name")
    r = e.run("edit", "4", "--body-file", e.file("d", cur.replace("Kept.", f"Kept {NODE2}.")),
              "--since", _sha(cur))
    refused_privately(r, "body line 2, column 6 (21 characters): rule board-node-id")
    expect(len(e.writes()) == w and body(e, "PVTI_a4") == cur, "nothing written")


@test("privacy: gh-board's own lines are not scanned: the Owner line's machine on a private "
      "list stops no note, status or add")
def _(e):
    names_list(e, text="box1\nbox9\n")
    expect_code(e.run("note", "3", "--body-file", e.file("n", "Progress.\n"), "--as", "s-one"), 0,
                "note on an item owned on box1:")
    expect_code(e.run("status", "4", "In Progress", "--as", "me", "--machine", "box9"), 0, "status:")
    expect("(box9" in body(e, "PVTI_a4"), "the Owner line has the machine")
    expect_code(e.run("add", "--title", "t", "--body-file", e.file("b", "B." + LINKS), "--status",
                      "In Progress", "--as", "me", "--machine", "box9"), 0, "add:")


@test("privacy: each list is read (~/.config/gh-board, ~/.config/devproc, the repo's "
      "privacy-local), in any case, only where no letter or digit touches the name")
def _(e):
    for where in ("gh-board", "devproc", "repo"):
        p = names_list(e, where)
        r = e.run("note", "4", "--body-file", e.file("n", f"on {PNAME.upper()}\n"), "--as", "me")
        refused_privately(r, "rule private-name")
        os.remove(p)
    names_list(e, text=f"#{PNAME}y\n\n  {PNAME}  \n")      # a comment line, a blank, spaces
    for text in (PNAME + "y", "x" + PNAME, PNAME + "9", PNAME + "x", f"#{PNAME}y"):
        expect_code(e.run("note", "4", "--body-file", e.file("n", text + "\n"), "--as", "me"), 0,
                    f"{text}:")
    for text in (f"a_{PNAME}-b", f"({PNAME})", f"{PNAME}.com"):
        refused_privately(e.run("note", "4", "--body-file", e.file("n", text + "\n"), "--as", "me"),
                          "rule private-name")


@test("privacy: a list that others can write, or a link: exit 2, nothing sent")
def _(e):
    p = names_list(e, mode=0o666)
    r = e.run("note", "4", "--body-file", e.file("n", "x\n"), "--as", "me")
    expect_code(r, 2)
    expect("chmod 600" in r[2], r[2])
    os.remove(p)
    real = e.file("real", PNAME + "\n")
    os.chmod(real, 0o600)
    os.symlink(real, p)
    r = e.run("note", "4", "--body-file", e.file("n", "x\n"), "--as", "me")
    expect_code(r, 2)
    expect("link" in r[2], r[2])
    expect(e.writes() == [], "nothing written")


@test("privacy: allow: a person's entry lets one rule's exact text through; another text, "
      "another case, or --override does not; a malformed entry is a config error (exit 2)")
def _(e):
    names_list(e)
    cap = PNAME.capitalize()
    e.write_cfg("t", dict(CFG, allow=[
        {"rule": "board-node-id", "text": NODE, "reason": "a test"},
        {"rule": "private-name", "text": cap, "reason": "a test"},
        {"rule": "email", "text": NODE2, "reason": "another rule's text"}]))
    expect_code(e.run("note", "4", "--body-file", e.file("n", f"{NODE} and {cap}\n"), "--as", "me"),
                0, "allowed:")
    w = len(e.writes())
    for text in (NODE2, PNAME):
        refused_privately(e.run("note", "4", "--body-file", e.file("n", text + "\n"), "--as", "me"),
                          planted=())
    refused_privately(e.run("note", "4", "--body-file", e.file("n", NODE2 + "\n"), "--as", "me",
                            "--override"), planted=())
    expect(len(e.writes()) == w, "nothing more written")
    good = {"rule": "email", "text": "x", "reason": "y"}
    for bad in ({"rule": "email", "text": "x"}, dict(good, rule="nope"), dict(good, extra=1),
                dict(good, text="a\nb"), dict(good, reason=" "), "not a list", [good, "x"]):
        e.write_cfg("t", dict(CFG, allow=bad if not isinstance(bad, dict) else [bad]))
        r = e.run("list")
        expect_code(r, 2, f"{bad!r}:")
        expect("allow" in r[2], r[2])


@test("privacy: the shared rules catch each kind of leak in gh-board too, and let the allowed "
      "forms through")
def _(e):
    H, U, A, M, E, N = "/ho", "/Us", "claude.", "-", "@", ".ts"
    leaks = [("home-path", f"cd {H}me/alice/src"), ("macos-home-path", f"{U}ers/alice/x"),
             ("claude-session-link", f"https://{A}ai/code/x"),
             ("claude-session-id", "id session_0" + "abcdefghij"),
             ("session-trailer", "Claude-Ses" + "sion: x"),
             ("uuid", f"3f2b9c1a{M}4d5e-4f60-8a7b-1c2d3e4f5a6b"), ("email", f"alice{E}example.com"),
             ("tailscale-name", f"box.tail1234{N}.net"), ("tailnet-address", "ping 100." + "101.2.3"),
             ("github-token", "gh" + "p_abcdefghijklmnopqrstuvwxyz0123456789"),
             ("private-key", "-----BEGIN OPENSSH " + "PRIVATE KEY-----"),
             ("board-node-id", "draft DI" + "_lAHOabcdefghijk1")]
    for rule, text in leaks:
        r = e.run("note", "4", "--body-file", e.file("n", text + "\n"), "--as", "me")
        refused_privately(r, f"rule {rule}", planted=())
        expect(text not in r[1] + r[2], f"{rule}: the text is shown")
    allowed = [f"{H}me/$u/x", f"63034620+AnapatAut{E}users.noreply.github.com",
               f"noreply{E}anthropic.com", "77777777-7777-4777-8777-777777777777", "100.63.1.1",
               "short fake ids PVT" + "_test1 PVTI" + "_t42"]
    expect_code(e.run("note", "4", "--body-file", e.file("n", "\n".join(allowed) + "\n"), "--as",
                      "me"), 0, "allowed forms:")
    expect(e.writes(), "written")


@test("privacy: the rules file: every rule named once and compiling; a broken, unnamed, "
      "duplicate or empty rules file, or none, stops the write (ConfigError)")
def _(e):
    code = ("import sys, tempfile; sys.path.insert(0, %r)\n"
            "from pathlib import Path\n"
            "from ghboard import privacy\n"
            "from ghboard.errors import ConfigError\n"
            "names = [n for n, _ in privacy.load_rules()]\n"
            "out = [str(len(names) == len(set(names)) and len(names) >= 20)]\n"
            "d = tempfile.mkdtemp()\n"
            "for text in ('good x\\nbroken (unclosed\\n', 'good x\\n\\\\bzorb\\n', 'a x\\na y\\n',\n"
            "             '# only\\n', None):\n"
            "    p = Path(d) / 'r'\n"
            "    if text is None:\n"
            "        p = Path(d) / 'missing'\n"
            "    else:\n"
            "        p.write_text(text)\n"
            "    privacy.RULES_FILE = p\n"
            "    try:\n"
            "        privacy.load_rules(); out.append('passed')\n"
            "    except ConfigError:\n"
            "        out.append('stop')\n"
            "print(' '.join(out))\n") % PLUGIN
    p = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    expect(p.stdout.strip() == "True stop stop stop stop stop", p.stdout + p.stderr)


# ============================== org boards =================================================

CFG_ORG = dict(CFG, org="acme", repo="acme/app")
ORG_REPO = "git@github.com:acme/app.git"


def org_state():
    """The test board as Project 3 of the organization acme (linked to acme/app), next to the
    user's own Project 3 (another board, same number)."""
    st = standard()
    st["projects"][0].update(owner="acme", repos=["acme/app"])
    st["orgs"] = ["acme"]
    mine = {"id": "PVT_mine3", "number": 3, "title": "Test Board", "owner": "tester",
            "repos": ["tester/proj"], "fields": FIELDS, "items": [item(800, 1)]}
    st["projects"].append(mine)
    return st


def org_setup(e, st=None, cfg=CFG_ORG):
    """Make the test's own folder the org board's (acme/app) and return it."""
    e.set(st or org_state())
    e.write_cfg("t", cfg)
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin", ORG_REPO], check=True)
    return e


@test("org board: list, show, add, status, note, done, edit, check on an organization's Project")
def _(e):
    org_setup(e)
    if True:
        expect_code(e.run("list"), 0, "list:")
        expect_code(e.run("show", "4"), 0, "show:")
        r = e.run("add", "--title", "new task", "--body-file", "-", stdin="Do it." + LINKS)
        expect_code(r, 0, "add:")
        expect_code(e.run("status", "4", "In Progress", "--as", "s-two", "--machine", "box1"), 0, "status:")
        note = e.file("n.md", "checked")
        expect_code(e.run("note", "4", "--body-file", note, "--as", "s-two"), 0, "note:")
        cur = e.run("show", "5")[1]
        sha = re.search(r"body-sha256: ([0-9a-f]{64})", cur).group(1)
        edited = e.file("b.md", "Body of task 5, edited." + LINKS)
        expect_code(e.run("edit", "5", "--body-file", edited, "--since", sha), 0, "edit:")
        expect_code(e.run("done", "4", "--as", "s-two"), 0, "done:")
        expect_code(e.run("check", "--dry-run"), 0, "check:")
        reads = [c for c in e.calls() if c["op"] in ("BoardRead", "ItemRead")]
        expect(reads and all(c["variables"]["owner"] == "acme" for c in reads), "every read names acme")
        expect(e.proj("PVT_mine3")["items"] == [item(800, 1)], "the user's own #3 untouched")


@test("org board: an owner of the wrong kind or login is a stop (exit 3), nothing written")
def _(e):
    cases = []
    st = org_state(); st["orgs"] = []          # acme is a user: its private #3 is not visible
    cases.append((st, CFG_ORG, ORG_REPO, "acme has no Project 3"))
    st = org_state(); st["projects"][0].update(owner="tester", repos=["acme/app"])
    st["projects"].pop()                       # the config's org is the user tester
    cases.append((st, dict(CFG_ORG, org="tester"), ORG_REPO,
                  "'tester' on GitHub is a User, not the Organization tester"))
    st = org_state(); st["orgs"] = ["acme", "tester"]       # a user board whose owner is an org
    st["projects"][0].update(owner="tester", repos=["tester/proj"])
    st["projects"].pop()
    cases.append((st, CFG, "git@github.com:tester/proj.git", "is a Organization, not the User tester"))
    st = org_state(); st["projects"][0]["answer_owner"] = {"__typename": "User", "login": "acme"}
    cases.append((st, CFG_ORG, ORG_REPO, "Project 3 is owned by User 'acme'"))
    st = org_state(); st["projects"][0]["answer_owner"] = {"__typename": "Organization", "login": "acme2"}
    cases.append((st, CFG_ORG, ORG_REPO, "Project 3 is owned by Organization 'acme2'"))
    st = org_state()
    cases.append((st, dict(CFG_ORG, org="nope"), ORG_REPO, "GitHub knows no Organization nope"))
    for st, cfg, url, want in cases:
        x = Env(st, cfg, url)
        try:
            for args in (("list",), ("done", "4"), ("done", "PVTI_a4")):
                r = x.run(*args)
                expect_code(r, 3, f"{want} {args}:")
                expect(want in r[2], f"says {want!r}: {r[2]}")
            expect(x.writes() == [], "no write")
            expect(x.guard() == [], f"{x.guard()}")
        finally:
            x.close()


@test("org board: the never list: \"Org/N\" stops that board; a plain number never names an org's Project")
def _(e):
    def never(x, data):
        path = os.path.join(x.cfgdir, "never.json")
        with open(path, "w") as f:
            f.write(json.dumps(data))
        os.chmod(path, 0o600)
    org_setup(e)
    for data, code in (([3], 0), (["acme/3"], 3), (["ACME/3"], 3), (["acme/4", "tester/3"], 0),
                       ([1, "acme/3"], 3)):
        never(e, data)
        r = e.run("list", "--board", "t")
        expect_code(r, code, f"org board, never {data}:")
        if code == 3:
            expect("acme's Project 3" in r[2] and "never list" in r[2], r[2])
    for data in (["acme"], ["acme/0"], ["a/b/3"], [3.0], [True], ["acme/x"], {"acme": 3}, [-1]):
        never(e, data)
        expect_code(e.run("list", "--board", "t"), 2, f"bad never list {data}:")
    os.remove(os.path.join(e.cfgdir, "never.json"))
    x = Env()
    try:
        for data, code in ((["tester/3"], 3), (["Tester/3"], 3), (["acme/3"], 0), ([3], 3)):
            never(x, data)
            expect_code(x.run("list", "--board", "t"), code, f"user board, never {data}:")
    finally:
        x.close()


@test("org board: init --org reads the org's Project; unlinked, unknown or a user: refused")
def _(e):
    org_setup(e)
    os.remove(os.path.join(e.cfgdir, "t.json"))
    if True:
        r = e.run("init", "t", "--number", "3", "--org", "acme", "--print")
        expect_code(r, 0, "init --org:")
        shown = json.loads(r[1].split("\n", 1)[1])
        expect(shown == CFG_ORG, f"{shown}")
        code, out = _run_tty(e, ["init", "t", "--number", "3", "--org", "ACME"], b"y\n")
        expect(code == 0, f"written: {code} {out}")
        expect(json.load(open(os.path.join(e.cfgdir, "t.json")))["org"] == "acme", "the org's own login")
        expect_code(e.run("list"), 0, "the new config works:")
        os.remove(os.path.join(e.cfgdir, "t.json"))
        r = e.run("init", "t", "--number", "3", "--print")    # no --org: the user's own #3
        expect_code(r, 1, "no --org in the org's repo (the user's #3 is another repo's):")
        expect("not linked to repo acme/app" in r[2], r[2])
        expect_code(e.run("init", "t", "--number", "3", "--org", "tester", "--print"), 3, "--org a user:")
        st = org_state(); st["projects"].pop()
        st["projects"][0].update(owner="tester", repos=["acme/app"],
                                 answer_owner={"__typename": "Organization", "login": "tester"})
        e.set(st)
        r = e.run("init", "t", "--number", "3", "--org", "tester", "--print")
        expect(r[0] == 3 and "is a User, not the Organization tester" in r[2],
               f"the owner itself is checked, not only the Project's owner: {r}")
        e.set(org_state())
        r = e.run("init", "t", "--number", "3", "--org", "nope", "--print")
        expect(r[0] == 3 and "knows no Organization nope" in r[2], f"unknown org: {r}")
        expect_code(e.run("init", "t", "--number", "9", "--org", "acme", "--print"), 3, "no such org Project:")
        expect_code(e.run("init", "t", "--number", "3", "--org", "bad_login", "--print"), 2, "bad --org:")
        st = org_state(); st["projects"][0]["repos"] = ["acme/site"]
        e.set(st)
        expect_code(e.run("init", "t", "--number", "3", "--org", "acme", "--print"), 1, "unlinked:")
        path = os.path.join(e.cfgdir, "never.json")
        with open(path, "w") as f:
            f.write('["acme/3"]')
        os.chmod(path, 0o600)
        before = len(e.calls())
        expect_code(e.run("init", "t", "--number", "3", "--org", "acme", "--print"), 3, "never:")
        expect(len(e.calls()) == before, "never list: no gh call")
        os.remove(path)


@test("org board: gh-board's own lines are scanned there (Owner line, note header): a private machine or name refused")
def _(e):
    org_setup(e)
    if True:
        names_list(e, text=PNAME + "\nbox1\n")
        for args in (("status", "4", "In Progress", "--as", "s-two", "--machine", "box1"),
                     ("status", "4", "In Progress", "--as", "s-two", "--machine", "BOX1"),
                     ("owner", "3", "--hand-to", "s-two", "--as", "s-one", "--machine", "box1"),
                     ("add", "--title", "t", "--body-file", "-", "--status", "In Progress",
                      "--as", "s-two", "--machine", "box1")):
            r = e.run(*args, stdin="x" + LINKS)
            refused_privately(r, "Owner line, column", "rule private-name", planted=(PNAME, "box1"))
            expect("every member sees it" in r[2] and "--machine" in r[2], f"the hint: {r[2]}")
        expect(e.calls() == [], "refused before any gh call")
        note = e.file("n.md", "fine text")
        r = e.run("note", "4", "--body-file", note, "--as", PNAME + "-1")
        refused_privately(r, "note header, column", "rule private-name", planted=(PNAME,))
        expect(e.writes() == [], "nothing written")
        expect_code(e.run("status", "4", "In Progress", "--as", "s-two", "--machine", "dev-box"), 0,
                    "a public machine name:")
    x = Env()   # a user board: own lines are not scanned (only the caller's text)
    try:
        names_list(x, text=PNAME + "\nbox1\n")
        expect_code(x.run("status", "4", "In Progress", "--as", "s-two", "--machine", "box1"), 0, "user board:")
        note = x.file("n.md", "fine text")
        expect_code(x.run("note", "5", "--body-file", note, "--as", PNAME + "-1"), 0, "user board note:")
    finally:
        x.close()


# ============================== check ======================================================

@test("check: a clean board: exit 0, no write")
def _(e):
    r = e.run("check")
    expect_code(r, 0)
    expect(e.writes() == [], "no write")
    expect("0 problems" in r[1], r[1])


@test("check: duplicate IDs: the oldest keeps it, newer ones get the next IDs")
def _(e):
    e.set(board([item(1, 1, "Done"), item(2, 2), item(3, 2), item(4, 3), item(5, 2)]))
    r = e.run("check")
    expect_code(r, 0)
    expect([num(e, f"PVTI_a{n}") for n in range(1, 6)] == [1.0, 2.0, 4.0, 3.0, 5.0],
           f"{[num(e, f'PVTI_a{n}') for n in range(1, 6)]}")


@test("check: missing IDs: next free, oldest first; an owned item too (logged)")
def _(e):
    e.set(board([item(1, 1, "Done"), item(2, None), item(3, None, "In Progress", body=owner_body("z")),
                 item(4, 2)]))
    r = e.run("check")
    expect_code(r, 0)
    expect((num(e, "PVTI_a2"), num(e, "PVTI_a3")) == (3.0, 4.0), r[1])


@test("check: a gap is reported (exit 1), never renumbered")
def _(e):
    e.set(board([item(1, 1), item(2, 2), item(3, 5)]))
    r = e.run("check")
    expect_code(r, 1)
    expect("missing 3, 4" in r[1], r[1])
    expect(e.writes() == [], "no write")


@test("check: Order on a Done item is cleared; no Status, Owner on Done/Todo, archived, Issue, "
      "broken ID or Order: reported")
def _(e):
    e.set(board([item(1, 1, "Done", 4), item(2, 2, None), item(3, 3, "Done", body=owner_body("q")),
                 item(4, 4, archived=True), item(5, 5, typ="ISSUE"), item(6, 6.5),
                 item(7, 7, "Todo", 1.5), item(8, 8, "Todo", body=owner_body("t"))]))
    r = e.run("check")
    expect_code(r, 1)
    expect("PVTF_ord" not in e.it("PVTI_a1")["values"], "Order cleared")
    for text in ("has no Status", "Done but has an Owner line", "archived", "ISSUE",
                 "6.5", "Order 1.5", "Todo but has an Owner line"):
        expect(text in r[1], f"reports {text!r}: {r[1]}")
    expect(num(e, "PVTI_a6") == 6.5, "broken ID untouched")


@test("check: an Issue or archived item without ID, or archived Done with Order: reported, not written")
def _(e):
    e.set(board([item(1, 1), item(2, None, typ="ISSUE"), item(3, None, "Done", archived=True),
                 item(4, 4, "Done", 2, archived=True)]))
    r = e.run("check")
    expect_code(r, 1)
    expect(e.writes() == [], "no write")
    expect(r[1].count("never written") == 2 and "not a writable draft" in r[1], r[1])


@test("check: the fixes are logged as check's, owner check skipped for them")
def _(e):
    e.set(board([item(1, 1), item(2, None, "In Progress", body=owner_body("z"))]))
    expect_code(e.run("check"), 0)
    expect(any(l["event"] == "write" and l["purpose"].startswith("check: ") for l in e.log()), "logged")


@test("check --dry-run: says what it would fix, writes nothing, exit 1, no lock needed")
def _(e):
    e.set(board([item(1, 1, "Done", 4), item(2, None)]))
    r = e.run("check", "--dry-run")
    expect_code(r, 1)
    expect("would fix" in r[1], r[1])
    expect(e.writes() == [], "no write")


@test("check: an item changed between the plan and its fix is skipped and reported")
def _(e):
    e.set(board([item(1, 1), item(2, None)]))
    e.fault(op="ItemRead", nth=1, mode="inject",
            inject={"set_value": {"item": "PVTI_a2", "field": "PVTF_id", "value": 2.0}})
    r = e.run("check")
    expect_code(r, 1)
    expect("changed while check ran" in r[1], r[1])
    expect(e.writes() == [], "no write")


# ============================== safeguards in code =========================================

@test("safeguard: gh.build_write refuses any mutation but the four (delete, archive, convert)")
def _(e):
    code = ("import sys; sys.path.insert(0, %r)\n"
            "from ghboard import gh\n"
            "bad = 0\n"
            "for m in ('deleteProjectV2Item', 'archiveProjectV2Item', 'convertProjectV2DraftIssueItemToIssue',"
            " 'updateProjectV2', 'deleteProjectV2'):\n"
            "    try:\n"
            "        gh.build_write([(m, {})])\n"
            "    except ValueError:\n"
            "        bad += 1\n"
            "print(bad, sorted(gh.ALLOWED))\n") % PLUGIN
    p = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    expect(p.stdout.startswith("5 "), p.stdout + p.stderr)
    expect(p.stdout.strip().endswith("['addProjectV2DraftIssue', 'clearProjectV2ItemFieldValue', "
                                     "'updateProjectV2DraftIssue', 'updateProjectV2ItemFieldValue']"),
           p.stdout)


def _unit(code):
    """Run Python with ghboard importable; the last line printed is the result."""
    head = ("import sys; sys.path.insert(0, %r)\n"
            "from ghboard import ops, rules\n"
            "from ghboard.board import Board, Item\n"
            "from ghboard.errors import BoardError\n"
            "import json\n"
            "cfg = json.loads(%r)\n"
            "ctx = ops.Ctx(Board('t', cfg), 'me')\n"
            "def item(**k):\n"
            "    d = dict(pvti='PVTI_a1', type='DRAFT_ISSUE', archived=False, created_at='x',\n"
            "             project_id='PVT_test1', draft_id='DI_a1', title='t', body='b',\n"
            "             id_raw=None, order_raw=None, status_option='o_todo')\n"
            "    d.update(k)\n"
            "    return Item(**d)\n"
            "def tries(it, changes, **kw):\n"
            "    try:\n"
            "        ops.guarded_write(ctx, it, changes, 'unit', **kw)\n"
            "    except BoardError as e:\n"
            "        return 'refused: ' + e.message\n"
            "    return 'written'\n") % (PLUGIN, json.dumps(CFG))
    p = subprocess.run([sys.executable, "-I", "-c", head + code], capture_output=True, text=True,
                       env={"PATH": "/nonexistent", "HOME": "/nonexistent"})
    return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else "no output: " + p.stderr[-500:]


@test("safeguard: guarded_write refuses to change an ID the item has (or without id_from)")
def _(e):
    for case in ("print(tries(item(id_raw=4.0), {'id': 9}, id_from={'id': None}))",
                 "print(tries(item(id_raw=None), {'id': 9}))",
                 "print(tries(item(id_raw=4.0), {'id': 9}, id_from={'id': 5.0}))"):
        r = _unit(case)
        expect(r.startswith("refused: internal: refused to change the ID"), f"{case}: {r}")


@test("safeguard: guarded_write refuses an item that did not pass the item check")
def _(e):
    for k in ("project_id='PVT_other1'", "type='ISSUE'", "archived=True", "draft_id=None"):
        r = _unit(f"print(tries(item({k}), {{'status': 'Done'}}))")
        expect(r.startswith("refused: internal: guarded_write needs"), f"{k}: {r}")


@test("safeguard: no source file names a delete or archive mutation outside the allowed list")
def _(e):
    hits = []
    for root in ("plugin",):
        for dirpath, _, files in os.walk(os.path.join(REPO, root)):
            for fn in files:
                if fn.endswith(".pyc"):
                    continue
                text = open(os.path.join(dirpath, fn), encoding="utf-8").read()
                for m in re.findall(r"\b(?:delete|archive|unarchive|convert)ProjectV2\w*", text):
                    hits.append(f"{fn}: {m}")
    expect(not hits, f"{hits}")


@test("safeguard: the ID of an item that has one is never changed (except check's duplicate fix)")
def _(e):
    # Every command on a clean board; then no ID differs.
    before = {i["id"]: num(e, i["id"]) for i in e.proj()["items"]}
    expect_code(e.run("done", "4"), 0, "done:")
    expect_code(e.run("order", "5", "8"), 0, "order:")
    expect_code(e.run("status", "5", "In Progress", "--as", "me"), 0, "status:")
    expect_code(e.run("edit", "2", "--body-file", e.file("b", "x"), "--since",
                      _sha(body(e, "PVTI_a2"))), 0, "edit:")
    expect_code(e.run("check"), 0, "check:")
    expect(len(e.writes()) == 4, f"{len(e.writes())} writes")
    after = {k: num(e, k) for k in before}
    expect(before == after, f"{before} -> {after}")


@test("audit log: every write and its result, mode 600, in a mode 700 folder")
def _(e):
    expect_code(e.run("done", "4"), 0)
    d = os.path.join(e.home, ".local", "state", "gh-board")
    expect(stat.S_IMODE(os.stat(d).st_mode) == 0o700, "folder 700")
    expect(stat.S_IMODE(os.stat(os.path.join(d, "t.log")).st_mode) == 0o600, "log 600")
    events = [l["event"] for l in e.log()]
    expect(events == ["write", "result"], f"{events}")
    expect(e.log()[1]["outcome"] == "ok", "result ok")


@test("source: ASCII-safe (no control, bidi or separator characters) in every tracked text file")
def _(e):
    bad = []
    for dirpath, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for fn in files:
            path = os.path.join(dirpath, fn)
            try:
                text = open(path, encoding="utf-8").read()
            except UnicodeDecodeError:
                bad.append(f"{fn}: not UTF-8")
                continue
            for ch in set(text):
                if (ord(ch) < 32 and ch not in "\n\t") or ch == "\x7f" or \
                        0x2028 <= ord(ch) <= 0x202e or 0x2066 <= ord(ch) <= 0x2069 or ch in "\u200e\u200f\u061c":
                    bad.append(f"{os.path.relpath(path, REPO)}: U+{ord(ch):04X}")
    expect(not bad, f"{bad}")


# ============================== init =======================================================

def _init_env(e, **proj):
    path = os.path.join(e.cfgdir, "t.json")
    if os.path.exists(path):
        os.remove(path)
    st = standard()
    st["projects"][0].update(proj)
    e.set(st)


@test("init --print: shows the config read from GitHub, writes nothing")
def _(e):
    _init_env(e)
    r = e.run("init", "t", "--number", "3", "--print")
    expect_code(r, 0)
    shown = json.loads(r[1].split("\n", 1)[1])
    expect(shown == CFG, f"{shown}")
    expect(not os.path.exists(os.path.join(e.cfgdir, "t.json")), "not written")
    expect(e.writes() == [], "no write to GitHub")


@test("init: no terminal to answer: not written, exit 1")
def _(e):
    _init_env(e)
    p = subprocess.run([GHB, "init", "t", "--number", "3"], capture_output=True, cwd=e.work,
                       env=e.env(), input=b"y\n", start_new_session=True)
    expect(p.returncode == 1, f"exit {p.returncode}: {p.stderr.decode()}")
    expect(not os.path.exists(os.path.join(e.cfgdir, "t.json")), "not written")


def _run_tty(e, args, answer):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(e.work)
        os.execve(GHB, [GHB, *args], e.env())
    out, sent, end = b"", False, time.monotonic() + 30
    while time.monotonic() < end:
        r, _, _ = select.select([fd], [], [], 0.2)
        if r:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            out += chunk
        if not sent and b"[y/N]" in out:
            os.write(fd, answer)
            sent = True
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), out.decode(errors="replace")


@test("init: 'y' typed on the terminal writes the config, mode 600; 'n' does not")
def _(e):
    _init_env(e)
    code, out = _run_tty(e, ["init", "t", "--number", "3"], b"n\n")
    expect(code == 1 and not os.path.exists(os.path.join(e.cfgdir, "t.json")), f"n: {code} {out}")
    code, out = _run_tty(e, ["init", "t", "--number", "3"], b"y\n")
    path = os.path.join(e.cfgdir, "t.json")
    expect(code == 0 and os.path.exists(path), f"y: {code} {out}")
    expect(stat.S_IMODE(os.stat(path).st_mode) == 0o600, "mode 600")
    expect(json.load(open(path)) == CFG, "content")
    expect_code(e.run("check"), 0, "the new config works:")


@test("init: a Project not linked to this repo on GitHub is refused (exit 1), nothing written")
def _(e):
    _init_env(e, repos=["tester/site"])   # another repo's board with the right fields
    r = e.run("init", "t", "--number", "3", "--print")
    expect_code(r, 1)
    expect("not linked to repo tester/proj" in r[2] and "'Test Board'" in r[2], f"says why: {r[2]}")
    expect(r[1] == "", f"no config shown: {r[1]!r}")
    code, out = _run_tty(e, ["init", "t", "--number", "3"], b"y\n")
    expect(code == 1 and not os.path.exists(os.path.join(e.cfgdir, "t.json")), f"not written: {code} {out}")
    _init_env(e, repos=[])
    expect_code(e.run("init", "t", "--number", "3", "--print"), 1, "linked to no repo:")
    _init_env(e, repos=["tester/site"])
    r = e.run("init", "t", "--number", "3", "--repo", "tester/site", "--print")
    expect_code(r, 0, "--repo the linked one:")
    expect(json.loads(r[1].split("\n", 1)[1])["repo"] == "tester/site", r[1])


@test("init: refused: public, never list, existing config, wrong or missing fields")
def _(e):
    _init_env(e, public=True)
    expect_code(e.run("init", "t", "--number", "3", "--print"), 3, "public:")
    _init_env(e)
    nv = os.path.join(e.cfgdir, "never.json")
    with open(nv, "w") as f:
        f.write("[3]")
    os.chmod(nv, 0o600)
    expect_code(e.run("init", "t", "--number", "3", "--print"), 3, "never:")
    os.remove(nv)
    e.write_cfg("t", CFG)
    expect_code(e.run("init", "t", "--number", "3", "--print"), 1, "exists:")
    os.remove(os.path.join(e.cfgdir, "t.json"))
    for fields in (FIELDS[1:], [dict(FIELDS[0], options=FIELDS[0]["options"] + [{"id": "o_x", "name": "Blocked"}])] + FIELDS[1:],
                   [FIELDS[0], dict(FIELDS[1], dataType="TEXT"), FIELDS[2]],
                   FIELDS + [dict(FIELDS[1], id="PVTF_id2")]):
        _init_env(e, fields=fields)
        e.write_cfg("x", CFG)  # keep another config around: init must not care
        os.remove(os.path.join(e.cfgdir, "x.json"))
        expect_code(e.run("init", "t", "--number", "3", "--print"), 1, f"fields {[f['name'] for f in fields]}:")
    expect_code(e.run("init", "t", "--number", "9", "--print"), 3, "no such Project:")
    expect_code(e.run("init", "Bad_Name", "--number", "3", "--print"), 2, "bad name:")


# ============================== CLI ========================================================

@test("cli: no command, unknown command, bad option: exit 2; --version")
def _(e):
    expect_code(e.run(), 2, "none:")
    expect_code(e.run("delete", "4"), 2, "delete:")
    expect_code(e.run("archive", "4"), 2, "archive:")
    expect_code(e.run("list", "--bogus"), 2, "bogus:")
    r = e.run("--version")
    expect_code(r, 0)
    expect(re.fullmatch(r"\d+\.\d+\.\d+\n", r[1]), r[1])
    pj = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))
    expect(r[1].strip() == pj["version"], f"--version {r[1].strip()} is plugin.json's {pj['version']}")


@test("cli: bin/gh-board (the repo's link) runs the plugin's CLI")
def _(e):
    link = os.path.join(REPO, "bin", "gh-board")
    expect(os.path.islink(link), "bin/gh-board is a link")
    expect(os.path.realpath(link) == os.path.realpath(GHB), os.path.realpath(link))
    p = subprocess.run([link, "--version"], capture_output=True, text=True)
    expect(p.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+\n", p.stdout), p.stdout + p.stderr)


@test("cli: a reader that closes the pipe early (| head -1): exit 141, no traceback")
def _(e):
    rd, wr = os.pipe()
    os.close(rd)
    p = subprocess.run([GHB, "show", "3"], stdout=wr, stderr=subprocess.PIPE, cwd=e.work, env=e.env())
    os.close(wr)
    err = p.stderr.decode()
    expect(p.returncode == 141, f"exit {p.returncode}: {err}")
    expect("Traceback" not in err and "Exception ignored" not in err, err)


@test("cli: runs isolated: a json.py in the folder and PYTHONPATH are not loaded")
def _(e):
    with open(os.path.join(e.work, "json.py"), "w") as f:
        f.write("raise SystemExit('planted json.py loaded')\n")
    e.extra_env["PYTHONPATH"] = e.work
    r = e.run("list")
    expect_code(r, 0)


# ============================== plugin: guard hook, skill, manifest ========================

GUARD = os.path.join(PLUGIN, "scripts", "guard.py")


def _guard(event, home, project, raw=None):
    """The guard's answer: None (passes) or the refusal reason."""
    env = {"PATH": "/usr/bin:/bin", "HOME": home, "CLAUDE_PROJECT_DIR": project}
    data = raw if raw is not None else json.dumps(event)
    p = subprocess.run([sys.executable, "-I", GUARD], input=data, capture_output=True,
                       text=True, env=env, timeout=30)
    if p.returncode != 0:
        return f"EXIT {p.returncode}: {p.stderr[-300:]}"
    if not p.stdout.strip():
        return None
    o = json.loads(p.stdout)["hookSpecificOutput"]
    assert o["hookEventName"] == "PreToolUse" and o["permissionDecision"] == "deny", o
    return o["permissionDecisionReason"]


def _bash(e, cmd, project=None):
    """The guard on a Bash call, the project folder the board's repo (e.work) unless given."""
    return _guard({"tool_name": "Bash", "tool_input": {"command": cmd}}, e.home, project or e.work)


@test("guard: gh project writes are refused in every form; reads of this folder's board pass")
def _(e):
    for cmd in ("gh project item-delete 3 --owner o --id x",
                "gh project item-archive 3 --owner o --id x",
                "gh project item-edit --id x --field-id f --text t",
                "gh project item-create 3 --owner o --title t",
                "gh project field-delete --id f", "gh project delete 3 --owner o",
                "gh project edit 3 --owner o --visibility PUBLIC", "gh project",
                "/usr/bin/gh project item-delete 3", "env GH_TOKEN=x gh project item-delete 3",
                "timeout 5 gh project item-delete 3", "FOO=1 gh project item-add 3",
                "sudo -E gh project close 3", "ls && gh project item-delete 3",
                "true; gh project copy 3", "x=$(gh project item-delete 3)",
                "bash -c 'gh project item-delete 3'", "sh -c \"gh project link 3\"",
                "eval gh project unlink 3", "gh project --owner o item-delete 3",
                "gh project -- item-delete 3", "xargs gh project item-delete < ids"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("gh project view 3 --owner tester", "gh project view 3 --owner @me",
                "gh project item-list 3 --owner tester --format json",
                "gh project field-list 3 --owner=TESTER", "gh project --owner @me view 3",
                "gh project item-list --format json --owner @me 3 -L 500",
                "gh-board list", "gh pr list", "git log", "ls",
                "git commit -m 'note: gh project item-create is refused'"):
        r = _bash(e, cmd)
        expect(r is None, f"{cmd!r} should pass: {r}")


@test("guard: a session reads only its own board: other boards, gh project list, no --owner: refused")
def _(e):
    for cmd in ("gh project list --owner tester", "gh project list", "gh project list --owner @me",
                "gh project view 1 --owner tester", "gh project view 3 --owner someone",
                "gh project item-list 1 --owner @me", "gh project field-list 4 --owner=tester",
                "gh project view 3", "gh project item-list 3 --owner @me --owner someone",
                "gh project view --owner @me", "gh project view x3 --owner @me",
                "gh project view 3 --owner", "gh project view 3 4 --owner @me",
                "ls && gh project item-list 1 --owner @me",
                "bash -c 'gh project view 1 --owner @me'"):
        r = _bash(e, cmd)
        expect(r and "refused" in r or r and "needs" in r, f"{cmd!r}: {r}")
    r = _bash(e, "gh project view 1 --owner tester")
    expect("Project 3 of tester" in r and "another repo's" in r, f"names this folder's board: {r}")
    for cmd in ("gh project list --owner tester", "gh project list --owner @me 3"):
        r = _bash(e, cmd)
        expect(r and "shows every board" in r, f"{cmd!r} says why: {r}")
    for cmd in ("gh project view 3 --owner", "gh project view 3", "gh project view 3 --owner @me --owner=@me"):
        r = _bash(e, cmd)
        expect(r and "needs exactly one --owner" in r, f"{cmd!r} says why: {r}")
    # A folder bound to no board (another repo, or none) reads no board.
    expect("no board" in (_bash(e, "gh project view 3 --owner @me", project=e.dir) or ""),
           "a folder outside a repo")
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin",
                    "git@github.com:tester/other.git"], check=True)
    r = _bash(e, "gh project view 3 --owner @me")
    expect(r and "no board is bound to repo tester/other" in r, f"another repo: {r}")


@test("guard: an org board: gh project reads need --owner ORG (not @me, not the user)")
def _(e):
    subprocess.run(["git", "-C", e.work, "remote", "set-url", "origin", ORG_REPO], check=True)
    e.write_cfg("t", CFG_ORG)
    for cmd in ("gh project view 3 --owner acme", "gh project item-list 3 --owner ACME --format json",
                "gh project field-list --owner=acme 3"):
        expect(_bash(e, cmd) is None, f"{cmd!r} should pass: {_bash(e, cmd)}")
    for cmd in ("gh project view 3 --owner @me", "gh project view 3 --owner tester",
                "gh project view 4 --owner acme", "gh project item-list 3 --owner acme2"):
        r = _bash(e, cmd)
        expect(r and "Project 3 of acme" in r, f"{cmd!r}: {r}")


@test("guard: a path into gh-board's configs but this folder's board config is refused")
def _(e):
    other = e.write_cfg("other", dict(CFG, repo="tester/other", number=4))
    nv = e.file("never-src", "[1]")
    os.replace(nv, os.path.join(e.cfgdir, "never.json"))
    os.chmod(os.path.join(e.cfgdir, "never.json"), 0o600)
    side = os.path.join(e.dir, "side")
    os.symlink(e.cfgdir, side)
    for cmd in ("cat ~/.config/gh-board/other.json", "cat " + other, "jq . ~/.config/gh-board/never.json",
                "ls ~/.config/gh-board", "ls -la ~/.config/gh-board/", "ls ~/.config/gh-board | wc -l",
                "cat ~/.config/gh-board/*.json", "cat ~/.config/*/other.json", "cat ~/.c*/gh-board/o*",
                "cat ~/.config/gh-board/zz*",
                "head -1 " + os.path.join(side, "other.json"), "grep -r repo " + side,
                "cat $HOME/.config/gh-board/t.json", "cat ${HOME}/.config/gh*/other.json",
                "cd ~/.config/gh-board && cat t.json",
                "cd ~ && cat .config/gh-board/t.json", "cat ~/.config/gh-board/t.json ~/.config/gh-board/other.json",
                "cat ~/.config/gh-board/nope.json", "diff --from-file=~/.config/gh-board/other.json x",
                "bash -c 'cat ~/.config/gh-board/other.json'",
                "bash <<'EOF'\ncat ~/.config/gh-board/other.json\nEOF"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("cat ~/.config/gh-board/t.json", "jq .repo " + os.path.join(e.cfgdir, "t.json"),
                "stat ~/.config/gh-board/t.json", "cat ~/.config/gh-board/../gh-board/t.json",
                "cat ~/.config/gh-boardx/a", "ls ~/.config", "echo 'see ~/.config/gh-board/x for it'",
                "cat <<'EOF'\nsee ~/.config/gh-board/other.json\nEOF", "ls ~/tools/*/x"):
        r = _bash(e, cmd)
        expect(r is None, f"{cmd!r} should pass: {r}")
    # A folder bound to no board reads no config.
    r = _bash(e, "cat ~/.config/gh-board/t.json", project=e.dir)
    expect(r and "no board" in r, f"no board: {r}")
    # Read, Grep, Glob.
    for tool, key, path in (("Read", "file_path", other), ("Read", "file_path", os.path.join(side, "other.json")),
                            ("Read", "file_path", os.path.join(e.cfgdir, "never.json")),
                            ("Grep", "path", e.cfgdir), ("Glob", "path", e.cfgdir + "/"),
                            ("Grep", "path", "~/.config/gh-board/other.json")):
        r = _guard({"tool_name": tool, "tool_input": {key: path, "pattern": "x"}}, e.home, e.work)
        expect(r and "own board" in r, f"{tool} {path}: {r}")
    for ti in ({"pattern": "~/.config/gh-board/*.json"}, {"pattern": e.cfgdir + "/o*"},
               {"path": os.path.join(e.home, ".config"), "pattern": "gh-board/*"},
               {"path": "~/.config", "pattern": "*/other.json"}):
        r = _guard({"tool_name": "Glob", "tool_input": ti}, e.home, e.work)
        expect(r and "own board" in r, f"Glob {ti}: {r}")
    for ti in ({"pattern": "**/*.py"}, {"pattern": "~/.config/gh-board/t.json"},
               {"path": e.work, "pattern": "*.md"}):
        r = _guard({"tool_name": "Glob", "tool_input": ti}, e.home, e.work)
        expect(r is None, f"Glob {ti} should pass: {r}")
    for tool, key, path in (("Read", "file_path", os.path.join(e.cfgdir, "t.json")),
                            ("Read", "file_path", os.path.join(e.work, "README.md")),
                            ("Grep", "path", e.work), ("Glob", "path", e.work), ("Grep", "path", None)):
        r = _guard({"tool_name": tool, "tool_input": {key: path, "pattern": "x"}}, e.home, e.work)
        expect(r is None, f"{tool} {path} should pass: {r}")


@test("guard: gh api graphql, gh api on projectsV2 and GraphQL URLs are refused; other gh api passes")
def _(e):
    for cmd in ("gh api graphql -f query='mutation{x}'", "gh api graphql --input -",
                "/usr/local/bin/gh api  graphql -F q=@f", "gh api -X POST graphql",
                "gh api users/o/projectsV2/3/items", "gh api /orgs/o/projectsv2/1",
                "curl -s -H 'Authorization: bearer x' https://api.github.com/graphql -d @q",
                "wget https://api.github.com/graphql", "bash -c 'gh api graphql -f query=x'"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("gh api repos/o/r", "gh api user", "gh api repos/o/r/pulls --paginate"):
        expect(_bash(e, cmd) is None, cmd)


@test("guard: commands naming gh-board's configs or install: only reading ones pass")
def _(e):
    for cmd in ("rm ~/.config/gh-board/t.json", "chmod 644 ~/.config/gh-board/t.json",
                "echo x > ~/.config/gh-board/t.json", "cat a >> .claude/gh-board/manifest.json",
                "chmod -R u+w .claude/gh-board/dist", "mv .claude/gh-board /tmp/x",
                "sed -i s/a/b/ " + os.path.join(e.home, ".config", "gh-board", "t.json"),
                "python3 -c 'open(\".config/gh-board/t.json\",\"w\")'",
                "ls .claude/gh-board && rm -rf .claude/gh-board"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("cat ~/.config/gh-board/t.json", "ls -la .claude/gh-board/dist",
                "stat ~/.config/gh-board/t.json", "jq . ~/.config/gh-board/t.json"):
        expect(_bash(e, cmd) is None, cmd)


@test("guard: redirects: into the configs or install, or an untold target, refused; others pass")
def _(e):
    other = os.path.join(e.home, "tools", "other", ".claude", "gh-board", "m")
    for cmd in ("echo x > ~/.config/gh-board/a.json", "echo x >>~/.config/gh-board/a.json",
                "echo x >| .claude/gh-board/m", "echo x &> .claude/gh-board/m",
                "echo x >& .claude/gh-board/m", "echo x >& .claude/gh-board/ls",
                "cat <> .claude/gh-board/m",
                "echo x > " + os.path.join(e.dir, ".claude", "gh-board", "m"),
                "echo x > " + other, "echo x > './.claude/gh-board/m'",
                "D=~/.config/gh-board; echo x > $D/a.json", "ls ~/.config/gh-board; echo > *.json",
                "cd ~/.config/gh-board && echo x > a.json", "ls .claude/gh-board; echo x > \"$OUT\"",
                "cd .claude/gh-board && echo x > m",
                "ls .claude/gh-board 'unbalanced > x", "sh -c 'echo x > ~/.config/gh-board/t'"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("ls -la ~/tools/alula/.claude/gh-board 2>&1 | head",
                "ls ~/tools/alula/.claude/gh-board 2>/dev/null", "cat ~/.config/gh-board/t.json >&2",
                "ls .claude/gh-board 1>&- 2>/dev/stderr", "echo a > /tmp/x.txt && ls .claude/gh-board",
                "ls .claude/gh-board > ~/docs/listing.txt", "echo 'a > b' && ls .claude/gh-board",
                "# it's a comment\ncat ~/.config/gh-board/t.json 2>&1",
                "echo hi # it's .claude/gh-board > x", "echo x > $OUT", "cd /tmp && echo x > a"):
        r = _bash(e, cmd)
        expect(r is None, f"{cmd!r} should pass: {r}")
    # A relative target is taken from the session's folder (the event's cwd).
    inst = os.path.join(e.dir, ".claude", "gh-board")
    r = _guard({"tool_name": "Bash", "tool_input": {"command": "echo x > m"}, "cwd": inst},
               e.home, e.dir)
    expect(r and "refused" in r, f"cwd inside the install: {r}")
    expect(_guard({"tool_name": "Bash", "tool_input": {"command": "echo x > m"}, "cwd": e.dir},
                  e.home, e.dir) is None, "cwd outside the install should pass")
    # An install folder that is a symlink: its real path is guarded too.
    proj, real = os.path.join(e.dir, "p2"), os.path.join(e.dir, "elsewhere")
    os.makedirs(os.path.join(proj, ".claude"))
    os.makedirs(real)
    os.symlink(real, os.path.join(proj, ".claude", "gh-board"))
    r = _guard({"tool_name": "Bash", "tool_input": {"command": "echo x > " + os.path.join(
        proj, ".claude", "gh-board", "m")}, "cwd": proj}, e.home, proj)
    expect(r and "refused" in r, f"symlinked install: {r}")


@test("guard: heredoc text is checked by what reads it: a shell runs it, cat or tee takes it as data")
def _(e):
    for cmd in ("bash <<'EOF'\nrm ~/.config/gh-board/a.json\nEOF",
                "bash <<'EOF'\necho x > .claude/gh-board/manifest.json\nEOF",
                "sh -s <<EOF\ngh project item-delete 3\nEOF",
                "python3 - <<'EOF'\nopen('.claude/gh-board/x','w').write('1')\nEOF",
                "cat <<EOF\n$(rm ~/.config/gh-board/a.json)\nEOF",
                "cat <<EOF\n`rm ~/.config/gh-board/a.json`\nEOF",
                "cat <<'EOF'\nok\nEOF\ngh project item-delete 3",
                "cat <<-END\n\tx\n\tEND\nrm .claude/gh-board/m",
                "echo '<<EOF'\ngh project item-delete 3\nEOF",
                "ls .claude/gh-board # <<EOF\necho > .claude/gh-board/m\nEOF",
                "tee ~/.config/gh-board/t <<'EOF'\nx\nEOF",
                "python3 - <<'EOF'\nimport shutil; shutil.rmtree('.claude/gh-board')\nEOF"):
        r = _bash(e, cmd)
        expect(r and "refused" in r, f"{cmd!r}: {r}")
    for cmd in ("cat > ~/docs/b.md <<'EOF'\nsee .claude/gh-board/ for the snapshot\nEOF",
                "cat <<'EOF'\nsee .claude/gh-board/ > there\nEOF",
                "cat <<\\EOF\n$(rm ~/.config/gh-board/a.json)\nEOF",
                "cat <<\"EOF\"\n`rm ~/.config/gh-board/a.json`\nEOF",
                "cat <<EOF > ~/docs/c.md\nplain text about ~/.config/gh-board, no $ HOME\nEOF",
                "cat <<-'END'\n\tsee .config/gh-board\n\tEND\ncat ~/.config/gh-board/t.json",
                "tee ~/docs/t <<'EOF'\nx .claude/gh-board\nEOF",
                "gh-board add --title t --body-file - <<'EOF'\nsee .claude/gh-board\nEOF",
                "cat <<<'.claude/gh-board' > ~/docs/x"):
        r = _bash(e, cmd)
        expect(r is None, f"{cmd!r} should pass: {r}")


@test("guard: Edit, Write, MultiEdit, NotebookEdit into the configs or the install are refused")
def _(e):
    cfg = os.path.join(e.home, ".config", "gh-board")
    inst = os.path.join(e.dir, ".claude", "gh-board")
    os.makedirs(cfg, exist_ok=True)
    os.makedirs(inst, exist_ok=True)
    side = os.path.join(e.dir, "sneaky")
    os.symlink(cfg, side)
    for tool, key, path in (("Edit", "file_path", os.path.join(cfg, "t.json")),
                            ("Write", "file_path", os.path.join(cfg, "new.json")),
                            ("MultiEdit", "file_path", os.path.join(inst, "manifest.json")),
                            ("NotebookEdit", "notebook_path", os.path.join(inst, "x.ipynb")),
                            ("Write", "file_path", ".claude/gh-board/dist/0.1.0/bin/gh-board"),
                            ("Edit", "file_path", os.path.join(side, "t.json")),
                            ("Write", "file_path", cfg)):
        r = _guard({"tool_name": tool, "tool_input": {key: path}}, e.home, e.dir)
        expect(r and "gh-board's" in r, f"{tool} {path}: {r}")
    for tool, path in (("Edit", os.path.join(e.dir, "README.md")),
                       ("Write", os.path.join(e.home, ".config", "gh-boardx", "a")),
                       ("Write", os.path.join(e.dir, ".claude", "settings.json"))):
        expect(_guard({"tool_name": tool, "tool_input": {"file_path": path}}, e.home, e.dir)
               is None, f"{tool} {path}")


@test("guard: an MCP tool that changes a Project is refused; other MCP tools pass")
def _(e):
    for t in ("mcp__github__update_project_item", "mcp__gh__add_project_v2_item",
              "mcp__x__projects_delete", "mcp__github__archive_project_item"):
        expect(_guard({"tool_name": t, "tool_input": {}}, e.home, e.dir), t)
    for t in ("mcp__github__list_issues", "mcp__github__get_project", "mcp__x__search"):
        expect(_guard({"tool_name": t, "tool_input": {}}, e.home, e.dir) is None, t)


@test("guard: broken input: a call that mentions gh is refused, others pass; exit 0 always")
def _(e):
    r = _guard(None, e.home, e.dir, raw='{"tool_name": "Bash", "tool_input": {"command": "gh pro')
    expect(r and "internal error" in r, f"{r}")
    expect(_guard(None, e.home, e.dir, raw="[1, 2]  gh") is not None, "bad JSON mentioning gh")
    expect(_guard(None, e.home, e.dir, raw='["gh project item-delete 3"]') is not None,
           "a JSON list (not an object) mentioning gh")
    expect(_guard(None, e.home, e.dir, raw="not json") is None, "garbage without gh passes")
    expect(_guard({"tool_name": "Bash", "tool_input": {"command": 7}}, e.home, e.dir) is None,
           "a non-string command passes (no gh in it)")
    expect(_guard({"tool_name": "Read", "tool_input": {"file_path": "x"}}, e.home, e.dir) is None,
           "Read passes")
    expect(_guard({"tool_name": "Read", "tool_input": {"file_path": 7}}, e.home, e.dir) is None,
           "a non-string Read path passes")


@test("plugin: manifest, hooks, skill and bin are wired to each other")
def _(e):
    pj = json.load(open(os.path.join(PLUGIN, ".claude-plugin", "plugin.json")))
    expect(pj["name"] == "gh-board" and re.fullmatch(r"\d+\.\d+\.\d+", pj["version"]), pj)
    hooks = json.load(open(os.path.join(PLUGIN, "hooks", "hooks.json")))["hooks"]
    pre = hooks["PreToolUse"][0]
    for t in ("Bash", "Edit", "Write", "MultiEdit", "NotebookEdit", "Read", "Grep", "Glob", "mcp__x"):
        expect(re.fullmatch(pre["matcher"], t), f"matcher covers {t}")
    expect(pre["hooks"][0]["command"] == 'python3 -I "${CLAUDE_PLUGIN_ROOT}/scripts/guard.py"',
           pre["hooks"][0]["command"])
    expect(pre["hooks"][0].get("onFailure") == "block",
           f"a failing guard blocks the call: onFailure {pre['hooks'][0].get('onFailure')!r}")
    expect("onFailure" not in hooks["SessionStart"][0]["hooks"][0], "SessionStart keeps the default")
    ss = hooks["SessionStart"][0]["hooks"][0]["command"]
    expect(ss.endswith("guard.py\" --session-start"), ss)
    p = subprocess.run([sys.executable, "-I", GUARD, "--session-start"], capture_output=True,
                       text=True)
    expect(p.returncode == 0 and "gh-board" in p.stdout and "refuses" in p.stdout, p.stdout)
    sk = open(os.path.join(PLUGIN, "skills", "gh-board", "SKILL.md"), encoding="utf-8").read()
    expect(sk.startswith("---\nname: gh-board\ndescription: "), sk[:80])
    expect(os.access(os.path.join(PLUGIN, "bin", "gh-board"), os.X_OK), "bin/gh-board runs")
    for cmd in ("list", "show", "add", "status", "order", "owner", "done", "note", "edit", "check"):
        expect(f"gh-board {cmd}" in sk, f"the skill names gh-board {cmd}")


# ============================== runner =====================================================

def main():
    for name, fn in TESTS:
        if not ONLY.search(name):
            continue
        e = Env()
        try:
            fn(e)
            g = e.guard()
            if g:
                raise Fail("guard: " + "; ".join(g))
            print(f"  ok    {name}", flush=True)
            results["pass"] += 1
        except Fail as f:
            print(f"  FAIL  {name}\n        {str(f)[:3000]}", flush=True)
            results["fail"] += 1
        except Exception:
            print(f"  FAIL  {name}\n        {traceback.format_exc()[-3000:]}", flush=True)
            results["fail"] += 1
        finally:
            e.close()
        if STOP and results["fail"]:
            sys.exit(1)
    print(f"gh-board tests: {results['pass']} passed, {results['fail']} failed")
    sys.exit(0 if results["fail"] == 0 and results["pass"] > 0 else 1)


if __name__ == "__main__":
    main()
