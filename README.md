# worktree-queue

worktree-queue (command: `wtq`) runs several coding agents in parallel on one git repository without letting them trample each other.
Each task gets its own git worktree, declares which paths it owns, is stopped and requeued when it stops making progress, and counts as done only when its own verify command passes at its final commit.
It is a small, dependency-free Python tool that works with any agent you can start from a shell command.

Supported platforms: macOS and Linux, Python 3.10 or later, git 2.31 or later. Windows is not supported.

## The four ideas

**1. One worktree per task.** Every task runs in its own git worktree on its own branch (`wtq/<task>`), created from a base branch. Agents sharing one checkout overwrite each other's edits, see each other's half-written files, and fight over the index; separate worktrees remove that whole class of failure. Cleanup never uses `--force`: a worktree with uncommitted or untracked files is kept and reported, and a branch is deleted only when it is already merged into the base.

**2. Path leases.** Each task lists the paths and globs it owns. Two tasks whose leases could match a common path never run at the same time, so parallel branches touch disjoint files and merge without conflicts. A pre-commit hook (installed only in that task's worktree) refuses a commit that touches a path outside the lease, and because hooks can be skipped with `--no-verify`, the same check runs again over the whole branch before a task can be verified. This prevents the slow failure where an agent "helpfully" edits a shared file and the conflict surfaces hours later at merge time.

**3. A watchdog.** An agent that has produced no new commit and no new log output for `--stall-minutes` is stopped (its whole process group: SIGTERM, then SIGKILL) and put back in the queue, keeping its worktree and commits. After `--max-attempts` attempts it is marked failed instead. This prevents a hung agent (waiting on a prompt, looping silently, stuck on a network call) from holding a lease and a slot indefinitely.

**4. Machine-verified done.** A task becomes `verified` only when (a) its branch has at least one commit, (b) every changed path is inside its lease, and (c) its verify command exits 0 in a fresh, detached checkout of the branch head. The agent's exit code and its "DONE" message are recorded but never decide anything. The evidence (command, exit code, commit, duration, output tail) is stored with the task. This prevents the most common failure of unattended agents: a confident claim of success on work that does not pass, or that only passes because of an uncommitted file in the agent's directory.

## Quickstart (about 2 minutes, no model or network needed)

Requirements: macOS or Linux, Python 3.10+, git 2.31+, and a git identity (`user.name` and `user.email`) configured, because the scripted agent makes commits. `python3` must be 3.10 or later; on a system where it is older, use a newer interpreter by name.

The whole story on a throwaway repository (two parallel tasks, one waiting on a lease, one stalled and requeued, one false "done" refused):

```sh
sh examples/demo.sh
```

Step by step, with the scripted fake agent in `examples/fake_agent.py`:

```sh
export WTQ=/path/to/this/checkout PYTHONPATH=/path/to/this/checkout
mkdir /tmp/wtq-try && cd /tmp/wtq-try
git init -q -b main && git commit -q --allow-empty -m "initial"

python3 -m wtq init --agent "python3 $WTQ/examples/fake_agent.py {brief}"
python3 -m wtq add $WTQ/examples/briefs/hello.md
python3 -m wtq run              # schedules, watches and verifies until nothing is left
python3 -m wtq status
python3 -m wtq log              # the event log
python3 -m wtq log hello --agent
git log --oneline wtq/hello     # the task's work, on its own branch
python3 -m wtq clean            # remove finished worktrees (branches are kept)
```

To use a real agent, give `init --agent` the command that starts it. The placeholders `{brief}`, `{worktree}`, `{task}` and `{attempt}` are filled in and shell-quoted for you (do not quote them yourself). The template is filled with Python's `str.format`, so a literal `{` or `}` in the command must be written `{{` or `}}`. The agent runs with its worktree as the working directory and also gets `WTQ_TASK`, `WTQ_ATTEMPT`, `WTQ_BRIEF` and `WTQ_WORKTREE` in its environment.

## Briefs

```markdown
id: add-greeting
verify: python -m unittest tests.test_greeting
owns:
  - src/greeting.py
  - tests/test_greeting.py

## Problem
## Expected outcome
## Definition of done
```

Header fields come first; the header ends at the first line starting with `#`. All three sections are required and must not be empty. Lease globs: `*`, `?` and `[...]` match within one path segment, `**` matches any number of segments, and a plain path such as `src/api` owns that path and everything under it.

## Commands

| command | what it does |
|---|---|
| `init` | create `.wtq/`, set the base branch, agent template, `--max-parallel`, `--stall-minutes`, `--max-attempts`, `--verify-timeout` |
| `add BRIEF...` | validate briefs (all or none) and queue them |
| `run [--once] [--policy mod:factory]` | start what may start, watch, verify; repeat until idle |
| `status [--json]` | one line per task, including why a queued task is waiting |
| `verify TASK` | re-run the done check, e.g. after a human fixed the branch |
| `requeue TASK [--reset-attempts]` | put a failed or verified task back in the queue |
| `clean [TASK...] [--delete-merged-branches]` | remove finished worktrees safely |
| `log [TASK] [--agent]` | event log, or an agent's output |
| `check TASK [--staged]` | exit 1 if the branch (or the staged change) leaves the lease; the hook runs this |

Merging is deliberately not a command: a verified branch is an ordinary branch, to be reviewed and merged however your project does that.

## Limitations and non-goals

This is a small tool that demonstrates four ideas, not a product.

- **Not a sandbox.** Agents run as your user. The lease hook and the verify step catch mistakes, not an adversarial agent: an agent could edit files under `.wtq/`, or, if its lease includes the tests its verify command runs, weaken those tests. Keep verify commands pointed at files outside the task's lease where you can, and use containers or VMs if you need isolation.
- **POSIX only.** File locking uses `fcntl` and the watchdog uses process groups, so macOS and Linux work and Windows does not. The code has no macOS-specific path, but the test suite has been run on macOS only.
- **Leases are released when a task finishes.** A verified but unmerged branch no longer holds its paths, so a later overlapping task starts from the base without that work. Merge before queueing overlapping work.
- **Do not merge the base branch into a task branch.** The lease check diffs from the commit the task started at, so merged-in base changes count as out-of-lease edits.
- **The watchdog only sees bytes and commits.** An agent that prints a heartbeat forever is never "stalled"; there is no wall-clock limit per task.
- **Verification is serial** and runs inside the scheduler loop, so a long verify command delays stall detection and new starts for every other task until it finishes.
- **Leftover background processes.** When an agent's leader process exits by itself, the scheduler does not signal its process group, because the group id may already belong to an unrelated process. Only a stalled agent or a timed-out verify command has its whole group stopped.
- **Overlap is conservative.** Two wildcard segments that might match a common name count as overlapping; this costs parallelism, never safety.
- **Worktrees live in `.wtq/worktrees/`.** `.wtq/` is added to `.git/info/exclude`, but tools that walk the directory tree without consulting git (some test runners) may descend into it; exclude `.wtq` in their configuration.
- `init` sets `extensions.worktreeConfig=true` in the repository so that the lease hook applies to one worktree only.

Larger tools cover more ground: terminal and session managers that run many agent sessions side by side, board-style task managers that dispatch work to agents, container-per-agent environments that provide real isolation, and merge queues that serialize integration. They are the right choice when you need those features. worktree-queue is meant to be read in an afternoon and to make four specific guarantees explicit.

## Design notes

- **State is plain files.** `.wtq/config.json`, one `tasks/<id>.json` per task, and an append-only `events.jsonl`. Every read-modify-write takes an exclusive `flock` on `.wtq/lock`, so concurrent CLI calls are safe; task files are replaced atomically (temp file, fsync, rename). A second `wtq run` is refused while one is active.
- **Crash recovery is re-running.** The scheduler keeps no state in memory that is not also on disk. On start it adopts agents that are still alive (checked by pid and process group, to avoid acting on a reused pid), sends agents that died to verification, and re-verifies tasks caught mid-verification. Agents run in their own session, so they survive a scheduler crash.
- **Task lifecycle.** `queued -> running -> verifying -> verified | failed`; a stall sends `running` back to `queued` while attempts remain. Every transition is an event.
- **Scheduling order.** Tasks start in the order they were added. A queued task that has to wait keeps its place: a later task whose lease overlaps it may not overtake it, so a wide lease is not starved by a stream of narrow ones.
- **Why a fresh checkout for verify.** The agent's worktree may contain uncommitted or untracked files. Verifying in a detached checkout of the branch head proves the commit, which is what will be merged.
- **Capacity policy hook.** `run --policy package.module:factory` loads an object with `may_start(task, running) -> (bool, reason)`, consulted after the concurrency cap and leases. The default allows everything; the reason a policy gives is shown in `status`.
- **Requeue keeps the worktree.** A requeued agent resumes on top of its own earlier commits; `WTQ_ATTEMPT` tells it which attempt this is.

## Development

```sh
python3 -m unittest discover -s tests
```

The tests create temporary git repositories, run the fake agent, and need no network.

## Related

[agent-ops-notes](https://github.com/HerrMar/agent-ops-notes) holds the lessons, templates and measurements from managing many coding agents on one codebase; worktree-queue applies some of the same ideas.

## License

MIT, Copyright (c) 2026 Charlie Ma; see `LICENSE`.
