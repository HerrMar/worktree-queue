"""The watchdog: decide whether a running agent is still making progress, and stop it if not.

Progress means a new commit on the task branch or new bytes in the agent's log. Anything
else (CPU use, an open network socket, a process that is merely alive) does not count:
an agent that is alive but silent for longer than the stall window is indistinguishable,
from the outside, from one that is stuck.
"""
from __future__ import annotations

import os
import signal
import time


def advance(progress: dict | None, log_size: int, head: str, now: float) -> dict:
    """Return the progress record, with a fresh timestamp only if something moved."""
    if progress and progress.get("log_size") == log_size and progress.get("head") == head:
        return progress
    return {"log_size": log_size, "head": head, "at": now}


def is_stalled(progress: dict, now: float, stall_minutes: float) -> bool:
    return now - progress["at"] >= stall_minutes * 60


def after_stall(attempts: int, max_attempts: int) -> str:
    """Status for a stalled task: back to the queue while attempts remain, else failed."""
    return "queued" if attempts < max_attempts else "failed"


def pid_is_ours(pid: int | None, pgid: int | None) -> bool:
    """True when `pid` is alive and still leads the process group we started.

    The group check guards against pid reuse after a scheduler restart: an unrelated
    process that inherited the pid would not be in our recorded group.
    """
    if not pid or not pgid:
        return False
    try:
        return os.getpgid(pid) == pgid
    except (ProcessLookupError, PermissionError):
        return False


def group_alive(pgid: int | None) -> bool:
    if not pgid:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def stop_group(pgid: int | None, grace: float = 3.0, child=None) -> None:
    """SIGTERM the whole process group, then SIGKILL whatever is left after `grace` seconds.

    Pass `child` (a Popen) when the group leader is our own child, so it is reaped while
    we wait: an unreaped zombie keeps the group visible (and on macOS makes killpg fail).

    Once the leader has been reaped, nothing reserves the group id any more: it may have
    been reused by an unrelated process. So a `child` that was already waited on is never
    signalled, and the group is re-checked for liveness right before SIGKILL. The price is
    that background processes left behind by a leader that exited on its own are not killed.
    """
    if child is not None and child.poll() is not None:
        return
    try:
        if not _signal_group(pgid, signal.SIGTERM):
            return
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if child is not None:
                child.poll()
            if not group_alive(pgid):
                return
            time.sleep(0.05)
        if group_alive(pgid):
            _signal_group(pgid, signal.SIGKILL)
    finally:
        if child is not None and child.poll() is None:
            child.wait()


def _signal_group(pgid: int | None, sig: int) -> bool:
    if not pgid:
        return False
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:  # only zombies left (macOS), or not ours: nothing we may signal
        return False
    return True
