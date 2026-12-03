#!/usr/bin/python3 -I
"""The mutant run: each mutant in tests/mutants.txt weakens a safeguard; its named test must FAIL.

  tests/mutate.py                 every mutant; exit 0 only if all are CAUGHT
  MUTANT_JOBS=4 tests/mutate.py   runs at a time (default 4)

First the baseline: the whole suite in an unchanged copy must pass (else exit 2). Then each
mutant in a copy of its own (the repo's tracked and new files, in a temporary folder removed
after): its text must be found exactly once and the file must still compile (else BROKEN);
its named test alone must FAIL: CAUGHT. Else the whole suite: a FAIL: CAUGHT (full); none:
SURVIVED. Exit 0 all CAUGHT, 1 not, 2 bad baseline or list.
"""

import os
import py_compile
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
JOBS = max(1, min(16, int(os.environ.get("MUTANT_JOBS", "4") or 4)))


def parse(path):
    mutants, cur = [], None
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.rstrip("\n")
            if line.startswith("#") or not line.strip():
                if cur:
                    mutants.append(cur)
                    cur = None
                continue
            if line.startswith("@ "):
                if cur:
                    mutants.append(cur)
                file, _, test = line[2:].partition(" | ")
                cur = {"line": n, "file": file.strip(), "test": test.strip(), "old": [], "new": []}
            elif line.startswith("- ") and cur:
                cur["old"].append(line[2:])
            elif line.startswith("+ ") and cur:
                cur["new"].append(line[2:])
            else:
                sys.exit(f"mutate: {path}:{n}: bad line: {line!r}")
    if cur:
        mutants.append(cur)
    return mutants


def files():
    p = subprocess.run(["git", "-C", REPO, "ls-files", "-z", "--cached", "--others",
                        "--exclude-standard"], capture_output=True, check=True)
    return [f for f in p.stdout.decode().split("\0") if f and os.path.isfile(os.path.join(REPO, f))]


def copy():
    d = tempfile.mkdtemp(prefix="ghb-mut.")
    for f in files():
        dst = os.path.join(d, f)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(os.path.join(REPO, f), dst, follow_symlinks=False)
    return d


def suite(d, only=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"), "LANG": "C.UTF-8"}
    if only:
        env.update(GHB_ONLY=re.escape(only), GHB_STOP_AT_FAIL="1")
    p = subprocess.run([sys.executable, "-I", os.path.join(d, "tests", "run.py")],
                       capture_output=True, env=env, timeout=900)
    out = p.stdout.decode(errors="replace")
    ran = len(re.findall(r"^  (?:ok|FAIL)  ", out, re.M))
    return p.returncode, out, ran


def one(m):
    d = copy()
    try:
        path = os.path.join(d, m["file"])
        text = open(path, encoding="utf-8").read()
        old, new = "\n".join(m["old"]), "\n".join(m["new"])
        if not old or text.count(old) != 1:
            return "BROKEN", f"text found {text.count(old) if old else 0} times"
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace(old, new))
        if path.endswith(".py") or "/ghboard/" in path or "/bin/" in path:
            try:
                py_compile.compile(path, doraise=True)
            except py_compile.PyCompileError as e:
                return "BROKEN", f"does not compile: {e.msg[:200]}"
        code, out, ran = suite(d, m["test"])
        if ran == 0:
            return "BROKEN", f"no test matches {m['test']!r}"
        if code != 0 and "  FAIL  " in out:
            return "CAUGHT", ""
        code, out, ran = suite(d)
        if code != 0 and "  FAIL  " in out:
            return "CAUGHT (full)", ""
        return "SURVIVED", ""
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    mutants = parse(os.path.join(REPO, "tests", "mutants.txt"))
    if not mutants:
        sys.exit("mutate: no mutants")
    d = copy()
    try:
        code, out, ran = suite(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    if code != 0 or ran == 0:
        print(out[-3000:])
        print("mutate: the baseline does not pass: no verdict")
        sys.exit(2)
    print(f"baseline: {ran} tests ok; {len(mutants)} mutants, {JOBS} at a time", flush=True)
    with ThreadPoolExecutor(JOBS) as ex:
        results = list(ex.map(one, mutants))
    caught = 0
    for m, (verdict, why) in zip(mutants, results):
        print(f"  {verdict:<14} mutants.txt:{m['line']}  {m['file']}  ({m['test']})"
              + (f": {why}" if why else ""))
        caught += verdict.startswith("CAUGHT")
    print(f"mutants: {caught} caught, {len(mutants) - caught} not")
    sys.exit(0 if caught == len(mutants) else 1)


if __name__ == "__main__":
    main()
