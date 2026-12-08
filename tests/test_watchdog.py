import fcntl
import os
import subprocess
import unittest
from unittest import mock

from helpers import RepoTestCase

from wtq import watchdog


class WatchdogRulesTest(unittest.TestCase):
    def test_progress_moves_only_on_new_output_or_commit(self):
        p = watchdog.advance(None, 10, "abc", now=100.0)
        self.assertIs(watchdog.advance(p, 10, "abc", now=500.0), p)
        self.assertEqual(watchdog.advance(p, 11, "abc", now=500.0)["at"], 500.0)
        self.assertEqual(watchdog.advance(p, 10, "def", now=500.0)["at"], 500.0)
        self.assertFalse(watchdog.is_stalled(p, now=159.0, stall_minutes=1))
        self.assertTrue(watchdog.is_stalled(p, now=160.0, stall_minutes=1))

    def test_retry_limit(self):
        self.assertEqual(watchdog.after_stall(1, 3), "queued")
        self.assertEqual(watchdog.after_stall(3, 3), "failed")


class StopGroupTest(unittest.TestCase):
    def test_reaped_leader_is_never_signalled(self):
        child = subprocess.Popen(["true"], start_new_session=True)
        child.wait()  # the group id may be reused from here on
        with mock.patch.object(os, "killpg") as killpg:
            watchdog.stop_group(child.pid, child=child)
        killpg.assert_not_called()

    def test_live_group_is_stopped_and_reaped(self):
        child = subprocess.Popen(["sleep", "30"], start_new_session=True)
        watchdog.stop_group(child.pid, child=child)
        self.assertIsNotNone(child.returncode)
        self.assertFalse(watchdog.group_alive(child.pid))


class StalledTaskTest(RepoTestCase):
    init_args = ("--stall-minutes", "0.02", "--max-attempts", "2")  # 1.2 s without progress = stalled

    def test_stalled_task_is_requeued_until_retry_limit(self):
        self.add_task("stuck", ["src/**"], "true", "say starting\nhang")
        self.run_until_idle()
        task = self.task("stuck")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["attempts"], 2)
        self.assertIn("retry limit reached", task["reason"])
        stalls = self.events("stalled", "stuck")
        self.assertEqual([e["requeued"] for e in stalls], [True, False])
        self.assertFalse(watchdog.group_alive(self.events("started", "stuck")[-1]["pid"]))

    def test_state_lock_is_free_while_a_stalled_group_is_stopped(self):
        self.add_task("stuck", ["src/**"], "true", "say starting\nhang")
        held = []
        real = watchdog.stop_group

        def spy(*args, **kwargs):
            with open(self.store.path("lock"), "a") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.append(False)
                except BlockingIOError:
                    held.append(True)
            return real(*args, **kwargs)

        with mock.patch.object(watchdog, "stop_group", spy):
            self.run_until_idle()
        self.assertTrue(held)
        self.assertEqual(held, [False] * len(held))

    def test_requeued_task_can_succeed_on_next_attempt(self):
        self.add_task("flaky", ["src/**"], "test -f src/f.txt",
                      "hang-on-attempt 1\nwrite src/f.txt f\ncommit second try")
        self.run_until_idle()
        task = self.task("flaky")
        self.assertEqual(task["status"], "verified", task)
        self.assertEqual(task["attempts"], 2)

    def test_agent_that_keeps_printing_is_not_stalled(self):
        self.add_task("busy", ["src/**"], "test -f src/b.txt", "work 3\nwrite src/b.txt b\ncommit busy")
        self.run_until_idle()
        self.assertEqual(self.task("busy")["status"], "verified")
        self.assertEqual(self.events("stalled", "busy"), [])


if __name__ == "__main__":
    unittest.main()
