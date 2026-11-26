"""The per-board lock (sessions on this machine queue) and the audit log of every write.

Both live in ~/.local/state/gh-board/ (mode 700): <board>.lock and <board>.log (mode 600).
"""

import errno
import fcntl
import json
import os
import stat
import sys
import time
from datetime import datetime, timezone

from .config import state_dir
from .errors import ConfigError, Refused


def _lock_timeout():
    try:
        t = float(os.environ.get("GH_BOARD_LOCK_TIMEOUT", "120"))
    except ValueError:
        t = 120.0
    return t if 0 <= t <= 3600 else 120.0


def _private_dir():
    d = state_dir()
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ConfigError(f"{d} must be your own folder, not a link")
    if st.st_mode & 0o077:
        os.chmod(d, 0o700)
    return d


def _open_private(path, flags):
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ConfigError(f"{path} is a link: remove it")
        raise ConfigError(f"cannot open {path}: {e.strerror}")
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise ConfigError(f"{path} must be your own regular file")
    return fd


class BoardLock:
    """flock on <board>.lock; waits up to GH_BOARD_LOCK_TIMEOUT seconds (default 120)."""

    def __init__(self, board):
        self.path = _private_dir() / f"{board}.lock"
        self.fd = None

    def __enter__(self):
        self.fd = _open_private(self.path, os.O_RDWR | os.O_CREAT)
        deadline = time.monotonic() + _lock_timeout()
        told = False
        while True:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(self.fd)
                    self.fd = None
                    raise Refused(f"another gh-board holds the lock of this board ({self.path}) "
                                  f"for over {_lock_timeout():g} s: try again later")
                if not told:
                    print("gh-board: waiting for another gh-board on this board…", file=sys.stderr, flush=True)
                    told = True
                time.sleep(0.2)

    def __exit__(self, *exc):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
            self.fd = None
        return False


def audit(board, event, **fields):
    """Append one JSON line to <board>.log. A log that cannot be written stops the command."""
    rec = {"time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "pid": os.getpid(), "event": event, **fields}
    fd = _open_private(_private_dir() / f"{board}.log", os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
