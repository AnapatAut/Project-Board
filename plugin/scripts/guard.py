"""gh-board's guard: a Claude Code hook in a folder where gh-board is installed.

  PreToolUse (no argument): reads the tool call (JSON on stdin) and refuses, with a reason:
    - Bash: `gh api graphql` (any), `gh api` on a projectsV2 path, a GitHub GraphQL URL (curl
      and the like), and `gh project` with any subcommand but list, view, item-list, field-list;
      a command naming gh-board's configs (~/.config/gh-board) or this folder's install
      (.claude/gh-board) unless every part of it only reads (cat, ls, head, ...); a redirect
      into either (or, in a command that names them, one whose target it cannot tell: a
      variable, a glob, a relative path after cd). Heredoc text is checked by what reads it:
      a shell runs it (checked as commands), a reading command (cat, ...) or tee takes it as
      data (not checked, unless unquoted with $( or `), anything else as commands;
    - Edit, Write, MultiEdit, NotebookEdit: a file in either of those folders;
    - an MCP tool whose name says it changes a Project (e.g. a project item update).
    Anything else is left to the normal permission flow (this hook never allows).
  --session-start: prints the one line every session in the folder starts with.

It stops accidents, not a session that sets out to go around it: commands are matched as text.
The board itself is written only by gh-board (gh-board's own gh calls are not tool calls).
Exit 0 always; a refusal is JSON on stdout. If the guard itself breaks, it refuses a Bash call
that mentions gh, and lets the rest through (a broken guard must not stop all work).
"""

import json
import os
import re
import shlex
import sys

READ_ONLY_PROJECT = {"list", "view", "item-list", "field-list"}
READ_ONLY_COMMANDS = {"cat", "ls", "head", "tail", "stat", "wc", "less", "more", "grep", "file",
                      "sha256sum", "diff", "jq", "gh-board", "realpath", "readlink", "test",
                      "[", "echo", "printf", "true", "cd"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
SESSION_LINE = ("This folder's planning board is kept with gh-board (command `gh-board`; read the "
                "skill gh-board before you touch the board). Never write the board with raw "
                "`gh project` or `gh api graphql`: the gh-board guard refuses them.")

_GRAPHQL_URL = re.compile(r"api\.github\.com/graphql|/api/graphql\b", re.I)
_SEPARATORS = re.compile(r"\|\||&&|[;|&\n]|\$\(|`|\(|\)")
_WRAPPERS = {"env", "command", "builtin", "exec", "nohup", "time", "nice", "sudo", "xargs",
             "stdbuf", "setsid", "timeout"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
_DATA_READERS = READ_ONLY_COMMANDS | {"tee"}
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z0-9_.@%+-]+))")
_DEV = {"/dev/null", "/dev/stdout", "/dev/stderr"}


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": "gh-board guard: " + reason}}))
    return 0


def guarded_dirs(project_dir):
    home = os.path.expanduser("~")
    dirs = [os.path.join(home, ".config", "gh-board")]
    if project_dir:
        dirs.append(os.path.join(project_dir, ".claude", "gh-board"))
    return [os.path.realpath(d) for d in dirs]


def _inside(path, d):
    return path == d or path.startswith(d.rstrip("/") + "/")


def _words(part):
    try:
        words = shlex.split(part, comments=False)
    except ValueError:  # an unbalanced quote (the split above ignores quotes): plain words
        words = part.split()
    while words:
        w = os.path.basename(words[0])
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            words = words[1:]  # VAR=value before the command
        elif w in _WRAPPERS:
            words = words[1:]
            while words and (words[0].startswith("-") or re.fullmatch(r"[0-9.]+[smhd]?", words[0])
                             or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0])):
                words = words[1:]  # its options, a timeout's duration, env's VAR=value
        else:
            break
    return words


def _project_subcommand(args):
    """The first word after `gh project` that is not an option ('' if none)."""
    i = 0
    while i < len(args):
        w = args[i]
        if w == "--":
            return args[i + 1] if i + 1 < len(args) else ""
        if w.startswith("-"):
            if "=" not in w and w in ("--owner", "-R", "--repo", "--format", "-q", "--jq",
                                      "-t", "--template", "-L", "--limit"):
                i += 1  # its value
            i += 1
            continue
        return w
    return ""


def heredocs(cmd):
    """(the command without its heredoc text and comments, [(offset of the << in it, text,
    quoted)]).

    Scans outside quotes, as the shell does: a << in a quoted string or a comment starts no
    heredoc. Text that never meets its end line runs to the end."""
    out, docs, pending, q, i, n = [], [], [], None, 0, len(cmd)
    pos = 0

    def put(t):
        nonlocal pos
        out.append(t)
        pos += len(t)

    while i < n:
        c = cmd[i]
        if q:
            if c == "\\" and q != "'" and i + 1 < n:
                put(cmd[i:i + 2])
                i += 2
                continue
            if c == ("'" if q == "$'" else q):
                q = None
            put(c)
            i += 1
            continue
        if c == "\\" and i + 1 < n and cmd[i + 1] != "\n":
            put(cmd[i:i + 2])
            i += 2
            continue
        if c == "$" and cmd.startswith("$'", i):
            q = "$'"
            put("$'")
            i += 2
            continue
        if c in "'\"":
            q = c
            put(c)
            i += 1
            continue
        if c == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|()"):
            j = cmd.find("\n", i)
            i = n if j < 0 else j  # a comment: dropped (it runs nothing)
            continue
        if cmd.startswith("<<<", i):
            put("<<<")
            i += 3
            continue
        m = _HEREDOC.match(cmd, i) if cmd.startswith("<<", i) else None
        if m:
            quoted = m.group(4) is None or m.group(0).lstrip("<-").lstrip(" \t").startswith("\\")
            delim = next(g for g in m.group(2, 3, 4) if g is not None)
            pending.append((pos, delim, m.group(1) == "-", quoted))
            put(m.group(0))
            i = m.end()
            continue
        if c == "\n" and pending:
            put(c)
            i += 1
            for at, delim, dash, quoted in pending:
                body = []
                while i < n:
                    j = cmd.find("\n", i)
                    line, i = (cmd[i:], n) if j < 0 else (cmd[i:j], j + 1)
                    if (line.lstrip("\t") if dash else line) == delim:
                        break
                    body.append(line)
                docs.append((at, "\n".join(body), quoted))
            pending = []
            continue
        put(c)
        i += 1
    docs.extend((at, "", quoted) for at, _, _, quoted in pending)
    return "".join(out), docs


def _parts(cmd):
    """[(start, end, text)] of the parts between separators."""
    out, at = [], 0
    for m in _SEPARATORS.finditer(cmd):
        out.append((at, m.start(), cmd[at:m.start()]))
        at = m.end()
    out.append((at, len(cmd), cmd[at:]))
    return out


def _redirect_targets(cmd):
    """The file targets of the command's redirects (>, >>, >|, &>, <>, >&FILE), or None if
    the command does not split into words (an unbalanced quote)."""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        return None
    out = []
    for k, t in enumerate(toks):
        if ">" not in t or t.strip("<>|&();") or k + 1 >= len(toks):
            continue
        nxt = toks[k + 1]
        if t.endswith("&") and re.fullmatch(r"[0-9]+-?|-", nxt):
            continue  # 2>&1, >&2, 1>&-: a copy of an open file, no file named
        out.append(nxt)
    return out


def _redirect_problem(target, cwd, guarded, has_cd, names_it):
    if target in _DEV:
        return None
    if re.search(r"[$`*?\[{]", target) or target.startswith("~") and (
            os.path.expanduser(target) == target):
        return "unknown" if names_it else None
    path = os.path.expanduser(target)
    if not os.path.isabs(path):
        if has_cd:
            return "unknown" if names_it else None
        path = os.path.join(cwd, path)
    real = os.path.realpath(path)
    if any(_inside(real, d) for d in guarded) or re.search(
            r"/\.(?:claude|config)/gh-board(?:/|$)", real):
        return "inside"
    return None


def check_bash(cmd, project_dir, depth=0, cwd=None):
    if depth > 3:
        return "a command nested too deep to check is refused"
    if _GRAPHQL_URL.search(cmd):
        return "a call to GitHub's GraphQL API is refused here: use gh-board"
    cwd = cwd or project_dir or os.getcwd()
    home = os.path.expanduser("~")
    names = [".config/gh-board", os.path.join(home, ".config", "gh-board"), ".claude/gh-board"]
    cmd, docs = heredocs(cmd)
    names_it = any(n in cmd for n in names)
    parts = _parts(cmd)
    has_cd = any((_words(p) or [""])[0] in ("cd", "pushd", "popd") for _, _, p in parts)
    targets = _redirect_targets(cmd)
    if targets is None:
        if names_it and ">" in cmd:
            return ("a redirect in a command that names gh-board's configs or install, in a "
                    "command the guard cannot split into words, is refused")
        targets = []
    guarded = guarded_dirs(project_dir)
    for t in targets:
        why = _redirect_problem(t, cwd, guarded, has_cd, names_it)
        if why == "inside":
            return (f"a redirect into gh-board's configs or install ({t}) is refused: they "
                    "change only through gh-board init and the installer")
        if why:
            return (f"a redirect whose target the guard cannot tell ({t}: a variable, a glob, "
                    "or a relative path after cd) in a command that names gh-board's configs "
                    "or install is refused")
    for at, text, quoted in docs:
        part = next((p for s, e, p in parts if s <= at <= e), "")
        words = _words(part)
        prog = os.path.basename(words[0]) if words else ""
        if prog in _DATA_READERS and (quoted or not re.search(r"\$\(|`", text)):
            continue  # data: cat, tee and the like take it as text
        r = check_bash(text, project_dir, depth + 1, cwd)
        if r:
            return r
        if prog not in _SHELLS and any(n in text for n in names):
            return (f"`{prog}` reading heredoc text that names gh-board's configs or install "
                    "is refused: only a reading command (cat, ...) or tee may take such text")
    for _, _, part in parts:
        words = _words(part)
        if not words:
            continue
        prog = os.path.basename(words[0])
        if prog in _SHELLS and "-c" in words[1:]:
            i = words.index("-c")
            if i + 1 < len(words):
                r = check_bash(words[i + 1], project_dir, depth + 1, cwd)
                if r:
                    return r
        if prog == "eval":
            r = check_bash(" ".join(words[1:]), project_dir, depth + 1, cwd)
            if r:
                return r
        if prog == "gh" and len(words) > 1:
            if words[1] == "project":
                sub = _project_subcommand(words[2:])
                if sub not in READ_ONLY_PROJECT:
                    return (f"`gh project {sub or '(no subcommand)'}` is refused here: write the "
                            "board with gh-board (only gh project list, view, item-list, "
                            "field-list may run)")
            if words[1] == "api":
                rest = " ".join(words[2:])
                if re.search(r"\bgraphql\b", rest, re.I):
                    return ("`gh api graphql` is refused here: it can write any Project; use "
                            "gh-board (gh-board show and list read the board)")
                if re.search(r"projectsv2", rest, re.I):
                    return "`gh api` on a projectsV2 path is refused here: use gh-board"
        if names_it and any(n in part for n in names) and prog not in READ_ONLY_COMMANDS:
            return (f"`{prog}` in a command that names gh-board's configs or install is "
                    "refused: only reading commands may name them; they change only through "
                    "gh-board init and the installer")
    return None


def check_edit(tool_input, project_dir):
    path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    if not isinstance(path, str) or not path:
        return None
    if not os.path.isabs(path):
        path = os.path.join(project_dir or os.getcwd(), path)
    real = os.path.realpath(path)
    for d in guarded_dirs(project_dir):
        if _inside(real, d):
            return (f"{path} is gh-board's (its configs or this folder's install): it changes "
                    "only through gh-board init and the installer")
    return None


_MCP_PROJECT_WRITE = re.compile(
    r"project.*(?:add|archive|clear|convert|copy|create|delete|edit|link|mark|move|remove|set|"
    r"unlink|update|write)|(?:add|archive|clear|convert|copy|create|delete|edit|link|move|remove|"
    r"set|unlink|update|write).*project", re.I)


def check(event, project_dir):
    tool = event.get("tool_name") or ""
    ti = event.get("tool_input") or {}
    if not isinstance(ti, dict):
        ti = {}
    if tool == "Bash":
        cmd = ti.get("command")
        cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else None
        return check_bash(cmd, project_dir, cwd=cwd) if isinstance(cmd, str) else None
    if tool in EDIT_TOOLS:
        return check_edit(ti, project_dir)
    if tool.startswith("mcp__") and _MCP_PROJECT_WRITE.search(tool):
        return f"{tool} may change a GitHub Project: write the board with gh-board"
    return None


def main(argv):
    if argv[1:] == ["--session-start"]:
        print(SESSION_LINE)
        return 0
    raw = sys.stdin.read(4_000_000)
    try:
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError("not an object")
        project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or event.get("cwd") or os.getcwd()
        reason = check(event, project_dir)
    except Exception as e:  # a broken guard: refuse only what may touch the board
        if re.search(r"\bgh\b|graphql", raw):
            return deny(f"internal error ({type(e).__name__}); a call that mentions gh is "
                        "refused until the guard works")
        return 0
    if reason:
        return deny(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
