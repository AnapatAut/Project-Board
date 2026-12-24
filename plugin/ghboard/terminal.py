"""A y/N question typed on the terminal (/dev/tty), not from a pipe: a person's answer.

A session's tool call has no terminal, so it gets "no". This stops accidents, not a session
that sets out to fake a terminal."""

import os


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
