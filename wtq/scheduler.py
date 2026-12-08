"""The scheduler: start queued tasks, watch running ones, verify finished ones.

Each `tick()` is three short phases. Phases that change state take the state lock; the
verify command itself runs outside the lock so `wtq status` stays responsive. All
decisions are made from the files under `.wtq/`, not from memory, so a scheduler that
crashed and is started again picks up where the files say it was:
  * a `running` task whose agent is still alive is adopted and watched;
  * a `running` task whose agent is gone moves on to verification;
  * a `verifying` task is verified again from scratch.
"""
from __future__ import annotations

import os
import shlex
import string
import subprocess
import time

from . import leases, verify, watchdog, worktrees
from .policy import AllowAll, CapacityPolicy
from .store import ACTIVE, Store

PLACEHOLDERS = ("brief", "worktree", "task", "attempt")


def render_agent(template: str, **values) -> str:
    """Fill the agent command template; every value is shell-quoted."""
    if not template.strip():
        raise ValueError("no agent command configured; set one with `wtq init --agent '...'`")
    names = {name for _, name, _, _ in string.Formatter().parse(template) if name is not None}
    unknown = sorted(names - set(PLACEHOLDERS))
    if unknown:
        raise ValueError(f"agent template uses unknown placeholder(s) {unknown}; available: {list(PLACEHOLDERS)}")
    return template.format(**{k: shlex.quote(str(v)) for k, v in values.items()})


def record_verdict(store: Store, task: dict, passed: bool, reason: str, evidence: dict) -> None:
    task.update(status="verified" if passed else "failed", reason=reason, evidence=evidence)
    store.save(task)
    store.event(task["id"], "verified" if passed else "verify_failed", reason=reason,
                commit=evidence.get("commit"), exit_code=evidence.get("exit_code"),
                duration_s=evidence.get("duration_s"))


class Scheduler:
    def __init__(self, store: Store, policy: CapacityPolicy | None = None):
        self.store = store
        self.policy = policy or AllowAll()
        self.children: dict[str, subprocess.Popen] = {}

    def run(self, once: bool = False, poll: float = 1.0) -> None:
        """Tick until no task is queued, running or verifying (or once, with `once`)."""
        with self.store.scheduler_lock():
            self.store.event(None, "scheduler_started", pid=os.getpid())
            while self.tick() and not once:
                time.sleep(poll)

    def tick(self) -> bool:
        config = self.store.config()
        self._watch(config)
        self._verify_finished(config)
        self._start_queued(config)
        return any(t["status"] in ("queued", *ACTIVE) for t in self.store.tasks())

    # -- phase 1: watch running agents ---------------------------------------
    def _watch(self, config: dict) -> None:
        stalled: list[tuple[str, int, int | None]] = []
        with self.store.locked():
            for task in self.store.tasks():
                if task["status"] == "running" and self._watch_one(task, config):
                    stalled.append((task["id"], task["attempts"], task.get("pgid")))
        for task_id, attempt, pgid in stalled:
            # Stopping a group can take seconds: do it without holding the state lock.
            watchdog.stop_group(pgid, child=self.children.pop(task_id, None))
            with self.store.locked():
                current = self.store.task(task_id)  # re-read: it may have changed meanwhile
                if current["status"] == "running" and current["attempts"] == attempt:
                    self._record_stall(current, config)

    def _watch_one(self, task: dict, config: dict) -> bool:
        """Update one running task from the files; True when it has stalled and must be stopped."""
        exited, exit_code = self._agent_exited(task)
        if exited:
            # The leader is reaped, so its group id may be reused: leftovers are not signalled.
            task.update(status="verifying", agent_exit_code=exit_code, reason="agent exited; verifying",
                        pid=None, pgid=None)
            self.store.save(task)
            self.store.event(task["id"], "agent_exited", exit_code=exit_code)
            return False
        now = time.time()
        log = self.store.agent_log(task["id"])
        size = log.stat().st_size if log.exists() else 0
        try:
            head = worktrees.head(self.store.worktree(task["id"]))
        except worktrees.GitError:
            head = "unreadable"
        progress = watchdog.advance(task.get("progress"), size, head, now)
        if progress is not task.get("progress"):
            task["progress"] = progress
            self.store.save(task)
        return watchdog.is_stalled(progress, now, config["stall_minutes"])

    def _agent_exited(self, task: dict) -> tuple[bool, int | None]:
        child = self.children.get(task["id"])
        if child is not None:
            code = child.poll()
            if code is not None:
                del self.children[task["id"]]
            return code is not None, code
        # Started by an earlier scheduler process: we can see whether it lives, not its exit code.
        return not watchdog.pid_is_ours(task.get("pid"), task.get("pgid")), None

    def _record_stall(self, task: dict, config: dict) -> None:
        attempts, limit = task["attempts"], config["max_attempts"]
        task["status"] = watchdog.after_stall(attempts, limit)
        task["reason"] = (f"stalled: no commit or log output for {config['stall_minutes']:g} min "
                          f"(attempt {attempts} of {limit})")
        if task["status"] == "failed":
            task["reason"] += "; retry limit reached"
        task.update(pid=None, pgid=None)
        self.store.save(task)
        self.store.event(task["id"], "stalled", attempt=attempts, requeued=task["status"] == "queued")

    # -- phase 2: verify agents that finished --------------------------------
    def _verify_finished(self, config: dict) -> None:
        for task in [t for t in self.store.tasks() if t["status"] == "verifying"]:
            try:
                passed, reason, evidence = verify.judge(self.store, task, config["verify_timeout"])
            except worktrees.GitError as exc:
                passed, reason, evidence = False, f"could not verify: {exc}", {}
            with self.store.locked():
                current = self.store.task(task["id"])
                if current["status"] == "verifying":  # not requeued by someone meanwhile
                    record_verdict(self.store, current, passed, reason, evidence)

    # -- phase 3: start what may start ---------------------------------------
    def _start_queued(self, config: dict) -> None:
        with self.store.locked():
            tasks = self.store.tasks()
            active = [t for t in tasks if t["status"] in ACTIVE]
            waiting: list[dict] = []  # earlier tasks keep their place: later ones may not overtake them
            for task in (t for t in tasks if t["status"] == "queued"):
                reason = self._wait_reason(task, active, waiting, config)
                if reason is None:
                    allowed, why = self.policy.may_start(task, active)
                    reason = None if allowed else f"policy: {why or 'not now'}"
                if reason is not None:
                    if task.get("waiting") != reason:
                        task["waiting"] = reason
                        self.store.save(task)
                    waiting.append(task)
                    continue
                if self._launch(task, config):
                    active.append(task)

    @staticmethod
    def _wait_reason(task: dict, active: list[dict], waiting: list[dict], config: dict) -> str | None:
        for others, label in ((active, "active task"), (waiting, "earlier queued task")):
            for other in others:
                pairs = leases.overlap(task["owns"], other["owns"])
                if pairs:
                    mine, theirs = pairs[0]
                    return f"lease {mine!r} overlaps {theirs!r} of {label} {other['id']}"
        if len(active) >= config["max_parallel"]:
            return f"max_parallel ({config['max_parallel']}) reached"
        return None

    def _launch(self, task: dict, config: dict) -> bool:
        task_id, attempt = task["id"], task["attempts"] + 1
        worktree, log_path = self.store.worktree(task_id), self.store.agent_log(task_id)
        try:
            base_commit = worktrees.ensure_worktree(self.store.root, worktree, task_id, config["base"])
            worktrees.install_lease_hook(self.store.root, worktree, self.store.path("hooks", task_id), task_id)
            command = render_agent(config["agent"], brief=self.store.path("briefs", f"{task_id}.md"),
                                   worktree=worktree, task=task_id, attempt=attempt)
            env = {**os.environ, "WTQ_TASK": task_id, "WTQ_ATTEMPT": str(attempt),
                   "WTQ_WORKTREE": str(worktree), "WTQ_BRIEF": str(self.store.path("briefs", f"{task_id}.md"))}
            with open(log_path, "ab") as log:
                log.write(f"--- wtq: attempt {attempt} of {task_id} started {time.ctime()}\n".encode())
                log.flush()
                proc = subprocess.Popen(command, shell=True, cwd=worktree, env=env, stdout=log,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        except (worktrees.GitError, OSError, ValueError) as exc:
            task.update(status="failed", reason=f"could not start: {exc}", waiting=None)
            self.store.save(task)
            self.store.event(task_id, "start_failed", error=str(exc))
            return False
        self.children[task_id] = proc
        task.update(status="running", attempts=attempt, pid=proc.pid, pgid=proc.pid, base_commit=base_commit,
                    started_at=time.time(), waiting=None, reason="", agent_exit_code=None,
                    progress=watchdog.advance(None, log_path.stat().st_size, worktrees.head(worktree), time.time()))
        self.store.save(task)
        self.store.event(task_id, "started", attempt=attempt, pid=proc.pid, command=command)
        return True
