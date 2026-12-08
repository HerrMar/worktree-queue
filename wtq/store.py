"""State under ``.wtq/``: config, one JSON file per task, an append-only event log.

Every read-modify-write of task state happens inside ``Store.locked()`` (an exclusive
``flock``), so concurrent CLI invocations never interleave. Task files are replaced
atomically (write to a temp file, fsync, rename), so a crash leaves either the old or the
new version, never a torn file. A torn last line in the event log is skipped on read.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Iterator

STATE_DIR = ".wtq"
ACTIVE = ("running", "verifying")
TERMINAL = ("verified", "failed")

DEFAULT_CONFIG = {
    "base": "main",
    "agent": "",
    "max_parallel": 2,
    "stall_minutes": 10.0,
    "max_attempts": 3,
    "verify_timeout": 600,
}


class StateError(Exception):
    """A problem the user can fix (missing init, unknown task, refused transition)."""


class Store:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.dir = self.root / STATE_DIR
        self._lock_depth = 0
        self._lock_file = None

    # -- layout -------------------------------------------------------------
    def path(self, *parts: str) -> Path:
        return self.dir.joinpath(*parts)

    def worktree(self, task_id: str) -> Path:
        return self.path("worktrees", task_id)

    def agent_log(self, task_id: str) -> Path:
        return self.path("logs", f"{task_id}.log")

    @classmethod
    def find(cls, start: Path) -> "Store":
        start = Path(start).resolve()
        for candidate in (start, *start.parents):
            if (candidate / STATE_DIR / "config.json").is_file():
                return cls(candidate)
        raise StateError(f"no {STATE_DIR}/config.json in {start} or above; run `wtq init` at the repository root")

    def create(self) -> None:
        for sub in ("tasks", "briefs", "logs", "worktrees", "hooks", "verify"):
            self.path(sub).mkdir(parents=True, exist_ok=True)
        if not self.path("config.json").exists():
            _atomic_write(self.path("config.json"), DEFAULT_CONFIG)

    # -- locking ------------------------------------------------------------
    @contextlib.contextmanager
    def locked(self) -> Iterator[None]:
        """Exclusive state lock. Re-entrant within one Store; blocks other processes."""
        if self._lock_depth == 0:
            self._lock_file = open(self.path("lock"), "a")
            fcntl.flock(self._lock_file, fcntl.LOCK_EX)
        self._lock_depth += 1
        try:
            yield
        finally:
            self._lock_depth -= 1
            if self._lock_depth == 0:
                fcntl.flock(self._lock_file, fcntl.LOCK_UN)
                self._lock_file.close()
                self._lock_file = None

    @contextlib.contextmanager
    def scheduler_lock(self) -> Iterator[None]:
        """Held for the lifetime of `wtq run`, so only one scheduler acts at a time."""
        with open(self.path("scheduler.lock"), "a+") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                handle.seek(0)
                raise StateError(f"another `wtq run` is active (pid {handle.read().strip() or '?'})") from None
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            yield

    # -- config -------------------------------------------------------------
    def config(self) -> dict:
        return {**DEFAULT_CONFIG, **_read_json(self.path("config.json"))}

    def save_config(self, config: dict) -> None:
        _atomic_write(self.path("config.json"), config)

    # -- tasks --------------------------------------------------------------
    def tasks(self) -> list[dict]:
        found = [_read_json(p) for p in self.path("tasks").glob("*.json")]
        return sorted(found, key=lambda t: t["seq"])

    def task(self, task_id: str) -> dict:
        path = self.path("tasks", f"{task_id}.json")
        if not path.is_file():
            raise StateError(f"unknown task {task_id!r} (see `wtq status`)")
        return _read_json(path)

    def save(self, task: dict) -> None:
        task["updated_at"] = time.time()
        _atomic_write(self.path("tasks", f"{task['id']}.json"), task)

    def next_seq(self) -> int:
        return max((t["seq"] for t in self.tasks()), default=0) + 1

    # -- events -------------------------------------------------------------
    def event(self, task_id: str | None, kind: str, **details) -> None:
        line = json.dumps({"ts": time.time(), "task": task_id, "event": kind, **details}, sort_keys=True)
        with open(self.path("events.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def events(self) -> list[dict]:
        out = []
        try:
            with open(self.path("events.jsonl"), encoding="utf-8") as handle:
                for line in handle:
                    with contextlib.suppress(ValueError):
                        out.append(json.loads(line))
        except FileNotFoundError:
            pass
        return out


def _read_json(path: Path) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_write(path: Path, data: dict) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
