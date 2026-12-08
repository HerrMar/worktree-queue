"""Shared test scaffolding: a throwaway git repository with wtq initialised and a fake agent."""
from __future__ import annotations

import contextlib
import io
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wtq import cli, watchdog  # noqa: E402
from wtq.scheduler import Scheduler  # noqa: E402
from wtq.store import Store  # noqa: E402

FAKE_AGENT = ROOT / "examples" / "fake_agent.py"
AGENT_TEMPLATE = f"{shlex.quote(sys.executable)} {shlex.quote(str(FAKE_AGENT))} {{brief}}"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class RepoTestCase(unittest.TestCase):
    """Each test gets a fresh repository, a fresh .wtq/ and no user or system git config."""

    init_args: tuple[str, ...] = ("--stall-minutes", "0.05", "--max-attempts", "3", "--max-parallel", "2")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wtq-test-")).resolve()
        env = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                                           "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.name", "Test")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "README.md").write_text("fixture\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "initial")
        self.cli("init", "--base", "main", "--agent", AGENT_TEMPLATE, *self.init_args)
        self.store = Store(self.repo)

    def tearDown(self):
        for task in self.store.tasks():  # never leave a fake agent running
            watchdog.stop_group(task.get("pgid"), grace=0.5)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["--root", str(self.repo), *argv])
        return code, out.getvalue()

    def add_task(self, task_id: str, owns: list[str], verify: str, script: str) -> None:
        text = "\n".join([
            f"id: {task_id}",
            f"verify: {verify}",
            "owns:",
            *(f"  - {p}" for p in owns),
            "",
            "## Problem", "Synthetic task for tests.", "",
            "## Expected outcome", "The scripted change exists.", "",
            "## Definition of done", "The verify command exits 0.", "",
            "```fake-agent", textwrap.dedent(script).strip(), "```", "",
        ])
        path = self.tmp / f"{task_id}.md"
        path.write_text(text)
        code, out = self.cli("add", str(path))
        self.assertEqual(code, 0, out)

    def run_until_idle(self, scheduler: Scheduler | None = None, timeout: float = 60.0) -> Scheduler:
        scheduler = scheduler or Scheduler(self.store)
        deadline = time.monotonic() + timeout
        while scheduler.tick():
            if time.monotonic() > deadline:
                self.fail(f"scheduler not idle after {timeout}s: {[(t['id'], t['status']) for t in self.store.tasks()]}")
            time.sleep(0.05)
        return scheduler

    def wait_for(self, predicate, timeout: float = 20.0, what: str = "condition") -> None:
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                self.fail(f"timed out waiting for {what}")
            time.sleep(0.05)

    def task(self, task_id: str) -> dict:
        return self.store.task(task_id)

    def events(self, kind: str, task_id: str | None = None) -> list[dict]:
        return [e for e in self.store.events() if e["event"] == kind and (task_id is None or e["task"] == task_id)]
