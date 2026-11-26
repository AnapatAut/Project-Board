"""Every call to GitHub goes through here: `gh api graphql --input -`, one request a call.

The request (query and variables) goes to gh as JSON on stdin, never as -f/-F arguments: gh
reads a file for a -F value that starts with "@", and argv has a length limit.

Reads may be retried (a 502, a timeout, a rate limit); writes are never retried: the caller
reads the board back instead. A write can only be one of the four mutations in ALLOWED,
built by write() below; no other code sends a mutation.
"""

import json
import os
import re
import subprocess
import time

from .errors import GhError

# The only mutations gh-board ever sends: name -> (input type, what the payload returns).
# Deleting, archiving or converting an item is not here, so it cannot be sent.
ALLOWED = {
    "addProjectV2DraftIssue": ("AddProjectV2DraftIssueInput!", "projectItem{id}"),
    "updateProjectV2ItemFieldValue": ("UpdateProjectV2ItemFieldValueInput!", "clientMutationId"),
    "clearProjectV2ItemFieldValue": ("ClearProjectV2ItemFieldValueInput!", "clientMutationId"),
    "updateProjectV2DraftIssue": ("UpdateProjectV2DraftIssueInput!", "draftIssue{id}"),
}

READ_RETRIES = 3  # attempts after the first, for a read only

# The only environment variables gh gets (an allowlist): what it needs to find its login, the
# keyring, certificates and a proxy. Not GH_DEBUG/DEBUG/GODEBUG (they print HTTP traffic, the
# token too), not GH_HOST/GH_ENTERPRISE_* (another host), not pagers or editors.
_KEEP_ENV = (
    "HOME", "PATH", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy",
    "ALL_PROXY", "all_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR",
)

_TRANSIENT_TEXT = re.compile(
    r"HTTP 5\d\d|timed? ?out|timeout|connection reset|unexpected EOF|\bEOF\b|rate limit|"
    r"TLS handshake|temporarily unavailable|something went wrong",
    re.IGNORECASE,
)


def _timeout():
    try:
        t = float(os.environ.get("GH_BOARD_GH_TIMEOUT", "30"))
    except ValueError:
        t = 30.0
    return t if 0 < t <= 300 else 30.0


def _backoff():
    try:
        b = float(os.environ.get("GH_BOARD_BACKOFF", "1"))
    except ValueError:
        b = 1.0
    return b if 0 <= b <= 30 else 1.0


def _env():
    env = {k: v for k, v in os.environ.items() if k in _KEEP_ENV}
    env.update(GH_PROMPT_DISABLED="1", NO_COLOR="1", CLICOLOR="0", GH_NO_UPDATE_NOTIFIER="1")
    return env


def _errors_text(errors):
    out = []
    for e in errors if isinstance(errors, list) else [errors]:
        if isinstance(e, dict):
            t = e.get("type") or (e.get("extensions") or {}).get("code") or ""
            out.append((f"{t}: " if t else "") + str(e.get("message", e)))
        else:
            out.append(str(e))
    return "; ".join(out)[:2000]


def _no_project(errors):
    return any(isinstance(e, dict) and str(e.get("message", "")).startswith(
        "Could not resolve to a ProjectV2 with the number") for e in errors
        if isinstance(errors, list))


def _transient_errors(errors):
    for e in errors if isinstance(errors, list) else []:
        if isinstance(e, dict):
            if e.get("type") in ("RATE_LIMITED", "SERVICE_UNAVAILABLE", "TIMEOUT"):
                return True
            if _TRANSIENT_TEXT.search(str(e.get("message", ""))):
                return True
    return False


def _send(document, variables):
    """One gh call. Returns the response's data; raises GhError on any failure."""
    body = json.dumps({"query": document, "variables": variables})
    try:
        p = subprocess.run(
            ["gh", "api", "graphql", "--input", "-"],
            input=body.encode(), capture_output=True, timeout=_timeout(), env=_env(),
        )
    except FileNotFoundError:
        raise GhError("gh is not installed or not on PATH")
    except subprocess.TimeoutExpired:
        raise GhError(f"gh did not answer within {_timeout():g} s", transient=True)
    out = p.stdout.decode("utf-8", "replace")
    err = p.stderr.decode("utf-8", "replace").strip()
    try:
        resp = json.loads(out) if out.strip() else None
    except ValueError:
        resp = None
    if isinstance(resp, dict) and resp.get("errors"):
        raise GhError("GitHub refused the request: " + _errors_text(resp["errors"]),
                      transient=_transient_errors(resp["errors"]),
                      no_project=_no_project(resp["errors"]))
    if p.returncode != 0:
        msg = err.splitlines()[-1] if err else f"gh exited {p.returncode}"
        raise GhError(f"gh failed: {msg[:500]}", transient=bool(_TRANSIENT_TEXT.search(err)))
    if not isinstance(resp, dict) or not isinstance(resp.get("data"), dict):
        raise GhError("gh returned no data (not a GraphQL answer)", transient=True)
    return resp["data"]


def read(document, variables):
    """A query (never a mutation), retried on transient failures."""
    if not re.match(r"\s*query\s+\w+", document):
        raise ValueError("gh.read takes a named query only")
    tries = 0
    while True:
        try:
            return _send(document, variables)
        except GhError as e:
            if not e.transient or tries >= READ_RETRIES:
                raise
            tries += 1
            time.sleep(_backoff() * (2 ** (tries - 1)))


def build_write(mutations):
    """The document and variables for a list of (mutation name, input dict), run in order."""
    if not mutations:
        raise ValueError("no mutation")
    decl, body, variables = [], [], {}
    for n, (name, inp) in enumerate(mutations):
        if name not in ALLOWED:
            raise ValueError(f"mutation {name!r} is not allowed")
        if not isinstance(inp, dict):
            raise ValueError("a mutation input must be a dict")
        itype, sel = ALLOWED[name]
        decl.append(f"$i{n}:{itype}")
        body.append(f"m{n}: {name}(input:$i{n}){{{sel}}}")
        variables[f"i{n}"] = inp
    document = f"mutation Write({','.join(decl)}){{{' '.join(body)}}}"
    # The guard on the result too: every mutation in the document is an allowed one.
    called = re.findall(r"\bm\d+: (\w+)\(", document)
    if len(called) != len(mutations) or any(c not in ALLOWED for c in called):
        raise ValueError("write document check failed")
    return document, variables


def write(mutations):
    """Send mutations once, never retried. Returns data; raises GhError (outcome unknown)."""
    document, variables = build_write(mutations)
    return _send(document, variables)
