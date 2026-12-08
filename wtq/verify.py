"""Machine-verified done: the only way a task reaches `verified`.

The judgement looks at the head of the task branch, never at what the agent printed or its
exit code:
  1. the branch has at least one commit beyond its base;
  2. every path changed since the base is inside the task's lease;
  3. the verify command exits 0 in a fresh, detached checkout of the branch head.
Step 3 uses a separate checkout so uncommitted or untracked files the agent left in its
worktree cannot make the check pass: what is verified is exactly the commit.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

from . import leases, worktrees
from .store import Store
from .watchdog import stop_group

TAIL_LINES = 20


def judge(store: Store, task: dict, timeout: float) -> tuple[bool, str, dict]:
    """Return (passed, reason, evidence) for the task's current branch head."""
    root, worktree = store.root, store.worktree(task["id"])
    commit = worktrees.head(root, worktrees.branch_name(task["id"]))
    evidence = {"commit": commit, "command": task["verify"],
                "worktree_dirty": worktree.exists() and worktrees.is_dirty(worktree)}

    if worktrees.commits_between(root, task["base_commit"], commit) == 0:
        return False, "no commits beyond the base; nothing to verify", evidence
    stray = leases.outside(task["owns"], worktrees.changed_between(root, task["base_commit"], commit))
    if stray:
        evidence["outside_lease"] = stray
        return False, "lease violation: " + ", ".join(stray), evidence

    evidence.update(_run_in_clean_checkout(store, task, commit, timeout))
    if evidence["timed_out"]:
        return False, f"verify command timed out after {timeout:g}s", evidence
    if evidence["exit_code"] != 0:
        return False, f"verify command exited {evidence['exit_code']}", evidence
    return True, "verify command exited 0", evidence


def _run_in_clean_checkout(store: Store, task: dict, commit: str, timeout: float) -> dict:
    scratch = store.path("verify", task["id"])
    output_path = store.path("logs", f"{task['id']}.verify.log")
    if scratch.exists():  # left behind by an interrupted earlier verification
        _drop_scratch(store, scratch)
    worktrees.checkout_detached(store.root, scratch, commit)
    started = time.time()
    try:
        with open(output_path, "wb") as output:
            proc = subprocess.Popen(task["verify"], shell=True, cwd=scratch, stdout=output,
                                    stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
            try:
                exit_code, timed_out = proc.wait(timeout=timeout), False
            except subprocess.TimeoutExpired:
                stop_group(proc.pid, child=proc)
                exit_code, timed_out = proc.wait(), True
    finally:
        _drop_scratch(store, scratch)
    tail = output_path.read_text(errors="replace").splitlines()[-TAIL_LINES:]
    return {
        "exit_code": exit_code,
        "timed_out": timed_out,
        "started_at": started,
        "duration_s": round(time.time() - started, 3),
        "output_tail": tail,
        "output_log": str(output_path),
    }


def _drop_scratch(store: Store, scratch: Path) -> None:
    try:
        worktrees.drop_checkout(store.root, scratch)
    except worktrees.GitError:
        # Not registered any more (e.g. a crash between steps): it is still our own scratch dir.
        if scratch.parent == store.path("verify") and scratch.exists():
            shutil.rmtree(scratch)
        worktrees.git(store.root, "worktree", "prune")
