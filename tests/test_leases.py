import unittest

from helpers import RepoTestCase

from wtq import leases
from wtq.scheduler import Scheduler


class LeaseGlobTest(unittest.TestCase):
    def test_overlap_rules(self):
        overlapping = [
            (["src/**"], ["src/app/main.py"]),
            (["src/api"], ["src/api/routes.py"]),       # a plain path owns everything below it
            (["src/*.py"], ["src/m*.py"]),               # both wild, compatible: treated as overlap
            (["**/test_*.py"], ["pkg/tests/test_x.py"]),
            (["docs"], ["docs"]),
        ]
        disjoint = [
            (["src/*.py"], ["tests/*.py"]),
            (["docs/*.md"], ["docs/*.txt"]),
            (["src/api"], ["src/apiv2"]),
            (["src/a/*.py"], ["src/b/**"]),
        ]
        for a, b in overlapping:
            self.assertTrue(leases.overlap(a, b), f"{a} vs {b}")
            self.assertTrue(leases.overlap(b, a), f"{b} vs {a}")
        for a, b in disjoint:
            self.assertFalse(leases.overlap(a, b), f"{a} vs {b}")
            self.assertFalse(leases.overlap(b, a), f"{b} vs {a}")

    def test_outside(self):
        lease = ["src/greet.py", "tests/**"]
        paths = ["src/greet.py", "tests/unit/test_greet.py", "README.md", "src/other.py"]
        self.assertEqual(leases.outside(lease, paths), ["README.md", "src/other.py"])


class LeaseSchedulingTest(RepoTestCase):
    init_args = ("--stall-minutes", "1", "--max-parallel", "3")

    def test_overlapping_task_waits_and_disjoint_task_runs_alongside(self):
        self.add_task("wide", ["src/**"], "test -f src/wide.txt",
                      "work 1.5\nwrite src/wide.txt wide\ncommit wide")
        self.add_task("narrow", ["src/narrow.txt"], "test -f src/narrow.txt",
                      "write src/narrow.txt narrow\ncommit narrow")
        self.add_task("docs", ["docs/**"], "test -f docs/d.txt",
                      "work 0.5\nwrite docs/d.txt d\ncommit docs")

        scheduler = Scheduler(self.store)
        scheduler.tick()
        self.assertEqual(self.task("wide")["status"], "running")
        self.assertEqual(self.task("docs")["status"], "running")
        narrow = self.task("narrow")
        self.assertEqual(narrow["status"], "queued")
        self.assertIn("overlaps 'src/**' of active task wide", narrow["waiting"])

        self.run_until_idle(scheduler)
        for task_id in ("wide", "narrow", "docs"):
            self.assertEqual(self.task(task_id)["status"], "verified", self.task(task_id))
        wide_exit = self.events("agent_exited", "wide")[0]["ts"]
        narrow_start = self.events("started", "narrow")[0]["ts"]
        self.assertGreaterEqual(narrow_start, wide_exit)


class OutOfLeaseCommitTest(RepoTestCase):
    def test_hook_refuses_commit_outside_lease(self):
        self.add_task("sneaky", ["src/**"], "true",
                      "write src/ok.txt ok\nwrite README.md changed\ncommit touch readme")
        self.run_until_idle()
        task = self.task("sneaky")
        self.assertEqual(task["status"], "failed")
        self.assertIn("no commits", task["reason"])
        code, log = self.cli("log", "sneaky", "--agent")
        self.assertIn("outside the lease of task sneaky", log)
        self.assertIn("README.md", log)

    def test_commit_bypassing_the_hook_is_rejected_at_verification(self):
        self.add_task("bypass", ["src/**"], "true",
                      "write src/ok.txt ok\nwrite README.md changed\ncommit-no-verify bypass hook")
        self.run_until_idle()
        task = self.task("bypass")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["reason"], "lease violation: README.md")
        code, out = self.cli("check", "bypass")
        self.assertEqual(code, 1)
        self.assertIn("README.md", out)


if __name__ == "__main__":
    unittest.main()
