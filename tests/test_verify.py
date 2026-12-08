import unittest

from helpers import RepoTestCase, git


class VerifiedDoneTest(RepoTestCase):
    def test_claimed_done_with_failing_verify_is_refused(self):
        self.add_task("liar", ["src/**"], "grep -q correct src/answer.txt",
                      "write src/answer.txt wrong\ncommit answer\nsay all tests pass, DONE")
        self.run_until_idle()
        task = self.task("liar")
        self.assertEqual(task["status"], "failed")
        self.assertEqual(task["agent_exit_code"], 0)  # the agent "succeeded"; it does not matter
        evidence = task["evidence"]
        self.assertEqual(evidence["exit_code"], 1)
        self.assertEqual(evidence["command"], "grep -q correct src/answer.txt")
        self.assertEqual(evidence["commit"], git(self.repo, "rev-parse", "wtq/liar"))
        self.assertGreaterEqual(evidence["duration_s"], 0)

    def test_no_commits_is_never_done(self):
        self.add_task("idle", ["src/**"], "true", "say nothing to do, DONE")
        self.run_until_idle()
        self.assertEqual(self.task("idle")["status"], "failed")
        self.assertIn("no commits", self.task("idle")["reason"])

    def test_verify_sees_only_the_commit_not_leftover_files(self):
        # The file verify needs exists in the worktree but was never committed.
        self.add_task("forgot", ["src/**"], "test -f src/needed.txt",
                      "write src/other.txt x\ncommit partial\nwrite src/needed.txt y")
        self.run_until_idle()
        task = self.task("forgot")
        self.assertEqual(task["status"], "failed")
        self.assertTrue(task["evidence"]["worktree_dirty"])

    def test_passing_verify_is_recorded_with_evidence(self):
        self.add_task("good", ["src/**"], "grep -q correct src/answer.txt",
                      "write src/answer.txt correct\ncommit answer")
        self.run_until_idle()
        task = self.task("good")
        self.assertEqual(task["status"], "verified")
        self.assertEqual(task["evidence"]["exit_code"], 0)
        self.assertEqual(task["evidence"]["commit"], git(self.repo, "rev-parse", "wtq/good"))
        self.assertEqual(len(self.events("verified", "good")), 1)

    def test_manual_verify_after_a_human_fix(self):
        self.add_task("fixme", ["src/**"], "grep -q correct src/answer.txt",
                      "write src/answer.txt wrong\ncommit answer")
        self.run_until_idle()
        self.assertEqual(self.task("fixme")["status"], "failed")
        worktree = self.store.worktree("fixme")
        (worktree / "src" / "answer.txt").write_text("correct\n")
        git(worktree, "commit", "-q", "-am", "human fix")
        code, out = self.cli("verify", "fixme")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.task("fixme")["status"], "verified")


if __name__ == "__main__":
    unittest.main()
