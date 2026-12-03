"""gh-board's guard: a Claude Code hook in a folder where gh-board is installed.

  PreToolUse (no argument): reads the tool call (JSON on stdin) and refuses, with a reason:
    - Bash: `gh api graphql` (any), `gh api` on a projectsV2 path, a GitHub GraphQL URL (curl
      and the like), and `gh project` with any subcommand but list, view, item-list, field-list;
      a command naming gh-board's configs (~/.config/gh-board) or this folder's install
      (.claude/gh-board) unless every part of it only reads (cat, ls, head, ...) with no `>`;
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


def check_bash(cmd, project_dir, depth=0):
    if depth > 3:
        return "a command nested too deep to check is refused"
    if _GRAPHQL_URL.search(cmd):
        return "a call to GitHub's GraphQL API is refused here: use gh-board"
    home = os.path.expanduser("~")
    names = [".config/gh-board", os.path.join(home, ".config", "gh-board"), ".claude/gh-board"]
    names_it = any(n in cmd for n in names)
    if names_it and ">" in cmd:
        return ("a redirect in a command that names gh-board's configs or install is refused: "
                "they change only through gh-board init and the installer")
    for part in _SEPARATORS.split(cmd):
        words = _words(part)
        if not words:
            continue
        prog = os.path.basename(words[0])
        if prog in _SHELLS and "-c" in words[1:]:
            i = words.index("-c")
            if i + 1 < len(words):
                r = check_bash(words[i + 1], project_dir, depth + 1)
                if r:
                    return r
        if prog == "eval":
            r = check_bash(" ".join(words[1:]), project_dir, depth + 1)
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
        return check_bash(cmd, project_dir) if isinstance(cmd, str) else None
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
