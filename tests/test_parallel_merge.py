import subprocess
import unittest

from helpers import RepoTestCase, git


class ParallelMergeTest(RepoTestCase):
    def test_two_disjoint_tasks_run_together_and_merge_cleanly(self):
        self.add_task("api", ["src/api/**"], "grep -q api src/api/handler.txt",
                      "work 1\nwrite src/api/handler.txt api\ncommit api handler")
        self.add_task("docs", ["docs/**"], "grep -q guide docs/guide.md",
                      "work 1\nwrite docs/guide.md guide\ncommit docs")
        self.run_until_idle()
        for task_id in ("api", "docs"):
            self.assertEqual(self.task(task_id)["status"], "verified", self.task(task_id))

        start = {e["task"]: e["ts"] for e in self.events("started")}
        end = {e["task"]: e["ts"] for e in self.events("agent_exited")}
        self.assertLess(max(start.values()), min(end.values()), "the two agents did not overlap in time")

        git(self.repo, "merge", "-q", "--no-edit", "wtq/api")
        git(self.repo, "merge", "-q", "--no-edit", "wtq/docs")
        for task_id in ("api", "docs"):
            check = subprocess.run(self.task(task_id)["verify"], shell=True, cwd=self.repo)
            self.assertEqual(check.returncode, 0, f"{task_id} verify fails after merge")

        code, out = self.cli("clean", "--delete-merged-branches")
        self.assertEqual(code, 0, out)
        self.assertFalse(self.store.worktree("api").exists())
        self.assertEqual(git(self.repo, "branch", "--list", "wtq/*"), "")


if __name__ == "__main__":
    unittest.main()
