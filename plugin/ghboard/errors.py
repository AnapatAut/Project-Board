"""The errors gh-board stops with, each with its exit code.

Exit codes:
  0  ok
  1  refused, or problems found (check), or a write that surely did not happen
  2  usage or config error
  3  safeguard stop: the Project or item is not the configured one, the Project is public,
     the folder's repo is not the board's, a Project on the never list
  4  a write whose outcome is unknown: read the board (gh-board check) before anything else
"""


class BoardError(Exception):
    code = 1

    def __init__(self, message, details=None):
        super().__init__(message)
        self.message = message
        self.details = details  # optional extra text, printed indented


class Refused(BoardError):
    code = 1


class UsageError(BoardError):
    code = 2


class ConfigError(BoardError):
    code = 2


class SafeguardStop(BoardError):
    code = 3


class WriteUnknown(BoardError):
    code = 4


class GhError(BoardError):
    """A gh call that failed. transient: worth retrying for a read (502, timeout, rate limit)."""

    code = 1

    def __init__(self, message, transient=False, details=None, no_project=False):
        super().__init__(message, details)
        self.transient = transient
        self.no_project = no_project  # GitHub: "Could not resolve to a ProjectV2 with the number N"
