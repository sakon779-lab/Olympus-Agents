# -*- coding: utf-8 -*-
"""One full chain at a time on this machine (OLY-48, 27 Nov 2026).

The rule was a person's habit ("one chain at a time") until the vulnerability KB started fix
cards on its own: a chain started by the daemon while a person's chain runs would share the
QA stack, the agents' clones and the token ledger's run id. `run_fullchain.py` now takes an OS
lock on a file for its whole life (released by the OS when it ends, crash included — the same
mechanism as the reranker's GPU slot), and a second chain is refused unless
CHAIN_ALLOW_PARALLEL=1. Whoever wants to START a chain asks `held()` first.
"""
import os
import tempfile

_HELD = None


def lock_path() -> str:
    return os.getenv("CHAIN_LOCK") or os.path.join(tempfile.gettempdir(), "olympus_fullchain.lock")


def _try_lock(f) -> bool:
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f) -> None:
    try:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _open():
    return os.fdopen(os.open(lock_path(), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0)), "r+b")


def holder() -> str:
    """What the holder wrote: '<pid> <card>' ("" when unknown)."""
    try:
        with open(lock_path(), "rb") as f:
            f.seek(16)
            return f.read(64).decode("utf-8", "ignore").strip("\x00 \r\n")
    except OSError:
        return ""


def claim(card: str = "") -> bool:
    """Take the machine's chain slot for the life of this process. True when this process holds it."""
    global _HELD
    if _HELD is not None:
        return True
    try:
        f = _open()
    except OSError:
        return True          # no lock file can be made: never stop a chain on our own plumbing
    if not _try_lock(f):
        f.close()
        return False
    try:
        f.seek(16)
        f.write(f"{os.getpid()} {card}".encode("utf-8")[:64].ljust(64, b" "))
        f.flush()
    except OSError:
        pass
    _HELD = f
    return True


def release() -> None:
    global _HELD
    f, _HELD = _HELD, None
    if f is not None:
        _unlock(f)
        f.close()


def held() -> bool:
    """Is a chain running on this machine right now (by another process)?"""
    if _HELD is not None:
        return True
    try:
        f = _open()
    except OSError:
        return False
    try:
        if _try_lock(f):
            _unlock(f)
            return False
        return True
    finally:
        f.close()
