import os
import signal
import subprocess
import sys
import unittest

from helpers import ROOT, RepoTestCase

from wtq.scheduler import Scheduler


class CrashRecoveryTest(RepoTestCase):
    init_args = ("--stall-minutes", "1")

    def start_scheduler(self) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-m", "wtq", "--root", str(self.repo), "run", "--poll", "0.1"],
                                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def test_scheduler_killed_mid_run_is_resumed_by_the_next_run(self):
        self.add_task("survivor", ["src/**"], "test -f src/s.txt", "work 2\nwrite src/s.txt s\ncommit survive")
        scheduler = self.start_scheduler()
        self.wait_for(lambda: self.task("survivor")["status"] == "running", what="agent start")
        os.kill(scheduler.pid, signal.SIGKILL)  # the agent runs in its own session and lives on
        scheduler.wait()
        self.assertEqual(self.task("survivor")["status"], "running")

        self.run_until_idle(Scheduler(self.store))
        task = self.task("survivor")
        self.assertEqual(task["status"], "verified", task)
        self.assertIsNone(task["agent_exit_code"])  # adopted: exit code unknowable, verify decides

    def test_task_left_in_verifying_is_verified_again(self):
        self.add_task("half", ["src/**"], "test -f src/h.txt", "write src/h.txt h\ncommit half")
        self.run_until_idle()
        with self.store.locked():  # simulate a crash in the middle of verification
            task = self.task("half")
            task["status"] = "verifying"
            self.store.save(task)
        (self.store.path("verify", "half")).mkdir()  # stale scratch checkout
        self.run_until_idle()
        self.assertEqual(self.task("half")["status"], "verified")
        self.assertEqual(len(self.events("verified", "half")), 2)

    def test_second_scheduler_is_refused_and_torn_log_line_is_ignored(self):
        self.add_task("slow", ["src/**"], "true", "work 2\nwrite src/x.txt x\ncommit x")
        scheduler = self.start_scheduler()
        self.wait_for(lambda: self.task("slow")["status"] == "running", what="agent start")
        code, out = self.cli("run", "--once")
        self.assertEqual(code, 2)
        self.assertIn("another `wtq run` is active", out)
        scheduler.wait(timeout=30)

        with open(self.store.path("events.jsonl"), "a") as handle:
            handle.write('{"ts": 1, "task": "slow", "ev')  # a write cut short by a crash
        self.assertTrue(self.events("verified", "slow"))


if __name__ == "__main__":
    unittest.main()
