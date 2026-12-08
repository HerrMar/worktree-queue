"""Command line interface: `wtq <command> --help` for details."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from . import brief, leases, policy, verify, worktrees
from .scheduler import Scheduler, record_verdict, render_agent
from .store import ACTIVE, STATE_DIR, TERMINAL, StateError, Store

DESCRIPTION = """\
Run several coding agents in parallel on one git repository, safely:
each task gets its own worktree, owns a declared set of paths (leases),
is stopped and requeued when it stops making progress (watchdog), and is
marked verified only when its verify command passes at its final commit."""

EPILOG = """\
typical flow:
  wtq init --base main --agent 'my-agent --prompt-file {brief} --cwd {worktree}'
  wtq add briefs/*.md
  wtq run
  wtq status
placeholders in --agent: {brief} {worktree} {task} {attempt} (shell-quoted for you)"""


def _store(args) -> Store:
    return Store.find(Path(args.root) if args.root else Path.cwd())


def cmd_init(args) -> int:
    root = worktrees.toplevel(Path(args.root) if args.root else Path.cwd())
    store = Store(root)
    store.create()
    worktrees.exclude_state_dir(root, STATE_DIR)
    config = store.config()
    for key in ("base", "agent", "max_parallel", "stall_minutes", "max_attempts", "verify_timeout"):
        value = getattr(args, key)
        if value is not None:
            config[key] = value
    if config["agent"]:
        render_agent(config["agent"], brief="b", worktree="w", task="t", attempt=1)  # validate placeholders
    for key in ("max_parallel", "max_attempts", "stall_minutes", "verify_timeout"):
        if config[key] <= 0:
            raise StateError(f"--{key.replace('_', '-')} must be greater than 0")
    try:
        worktrees.git(root, "rev-parse", "--verify", "--quiet", config["base"] + "^{commit}")
    except worktrees.GitError:
        raise StateError(f"base branch {config['base']!r} does not exist (yet); create it or pass --base") from None
    store.save_config(config)
    print(f"initialised {store.dir}")
    for key, value in sorted(config.items()):
        print(f"  {key}: {value}")
    return 0


def cmd_add(args) -> int:
    store = _store(args)
    with store.locked():
        known = {t["id"] for t in store.tasks()}
        parsed = [brief.load(Path(p)) for p in args.briefs]  # validate all before adding any
        for b in parsed:
            if b.id in known:
                raise StateError(f"task {b.id!r} already exists")
            known.add(b.id)
        for b, source in zip(parsed, args.briefs):
            shutil.copyfile(source, store.path("briefs", f"{b.id}.md"))
            store.save({"id": b.id, "seq": store.next_seq(), "status": "queued", "owns": b.owns,
                        "verify": b.verify, "attempts": 0, "reason": "", "created_at": time.time()})
            store.event(b.id, "added", owns=b.owns, verify=b.verify)
            print(f"queued {b.id}  owns: {', '.join(b.owns)}")
    return 0


def cmd_run(args) -> int:
    store = _store(args)
    Scheduler(store, policy.load(args.policy)).run(once=args.once, poll=args.poll)
    counts: dict[str, int] = {}
    for task in store.tasks():
        counts[task["status"]] = counts.get(task["status"], 0) + 1
    print("run finished: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())))
    return 0 if all(s != "failed" for s in counts) else 1


def _describe(task: dict) -> str:
    if task["status"] == "queued" and task.get("waiting"):
        return "waiting: " + task["waiting"]
    detail = task.get("reason", "")
    evidence = task.get("evidence") or {}
    if task["status"] in TERMINAL and "commit" in evidence:
        detail += f" @ {evidence['commit'][:10]}"
        if evidence.get("duration_s") is not None:
            detail += f" in {evidence['duration_s']:.1f}s"
    return detail


def cmd_status(args) -> int:
    tasks = _store(args).tasks()
    if args.json:
        print(json.dumps(tasks, indent=2, sort_keys=True))
        return 0
    if not tasks:
        print("no tasks; add one with `wtq add BRIEF.md`")
        return 0
    width = max(len(t["id"]) for t in tasks)
    print(f"{'TASK':<{width}}  {'STATUS':<9}  TRIES  DETAIL")
    for task in tasks:
        print(f"{task['id']:<{width}}  {task['status']:<9}  {task['attempts']:>5}  {_describe(task)}")
    return 0


def cmd_verify(args) -> int:
    store = _store(args)
    task = store.task(args.task)
    if task["status"] in ACTIVE or task["status"] == "queued":
        raise StateError(f"task {args.task} is {task['status']}; verify runs on a stopped task")
    if "base_commit" not in task:
        raise StateError(f"task {args.task} never started; there is no branch to verify")
    passed, reason, evidence = verify.judge(store, task, store.config()["verify_timeout"])
    with store.locked():
        current = store.task(args.task)
        if current["status"] != task["status"]:
            raise StateError(f"task {args.task} changed to {current['status']} during verification; not recorded")
        record_verdict(store, current, passed, reason, evidence)
    print(f"{args.task}: {'verified' if passed else 'FAILED'} - {reason}")
    for line in evidence.get("output_tail", []) if not passed else []:
        print("  | " + line)
    return 0 if passed else 1


def cmd_requeue(args) -> int:
    store = _store(args)
    with store.locked():
        task = store.task(args.task)
        if task["status"] in ACTIVE:
            raise StateError(f"task {args.task} is {task['status']}; wait for it or let the watchdog stop it")
        task.update(status="queued", reason="requeued by hand", waiting=None)
        if args.reset_attempts:
            task["attempts"] = 0
        store.save(task)
        store.event(args.task, "requeued", reset_attempts=args.reset_attempts)
    print(f"requeued {args.task} (attempts so far: {task['attempts']})")
    return 0


def cmd_clean(args) -> int:
    store = _store(args)
    base = store.config()["base"]
    kept = 0
    with store.locked():
        tasks = [store.task(t) for t in args.tasks] if args.tasks else store.tasks()
        for task in tasks:
            if task["status"] not in TERMINAL:
                if args.tasks:
                    print(f"skipped {task['id']}: it is {task['status']}")
                continue
            problem = worktrees.remove_worktree(store.root, store.worktree(task["id"]))
            if problem:
                kept += 1
                print(problem)
                continue
            shutil.rmtree(store.path("hooks", task["id"]), ignore_errors=True)
            note = ""
            if args.delete_merged_branches:
                merged = worktrees.delete_branch_if_merged(store.root, task["id"], base)
                note = " and deleted its merged branch" if merged else f"; branch kept (not merged into {base})"
            store.event(task["id"], "cleaned", branch_deleted=bool(note.startswith(" and")))
            print(f"removed worktree of {task['id']}{note}")
    return 1 if kept else 0


def cmd_log(args) -> int:
    store = _store(args)
    if args.agent:
        if not args.task:
            raise StateError("--agent needs a task id")
        path = store.agent_log(args.task)
        lines = path.read_text(errors="replace").splitlines() if path.exists() else []
        print("\n".join(lines[-args.lines:]) if lines else f"(no agent output yet in {path})")
        return 0
    events = [e for e in store.events() if not args.task or e.get("task") == args.task]
    for event in events[-args.lines:]:
        ts = time.strftime("%H:%M:%S", time.localtime(event.pop("ts", 0)))
        task, kind = event.pop("task", None) or "-", event.pop("event", "?")
        rest = " ".join(f"{k}={json.dumps(v)}" for k, v in sorted(event.items()) if v is not None)
        print(f"{ts}  {task:<16} {kind:<17} {rest}")
    return 0


def cmd_check(args) -> int:
    store = _store(args)
    task = store.task(args.task)
    if args.staged:
        paths, what = worktrees.staged(Path.cwd()), "this commit"
    else:
        if "base_commit" not in task:
            raise StateError(f"task {args.task} has not started yet; nothing to check")
        branch = worktrees.branch_name(args.task)
        paths, what = worktrees.changed_between(store.root, task["base_commit"], branch), "the task branch"
    stray = leases.outside(task["owns"], paths)
    if stray:
        print(f"wtq: {what} touches paths outside the lease of task {args.task}:", file=sys.stderr)
        for p in stray:
            print(f"  {p}", file=sys.stderr)
        print(f"lease: {', '.join(task['owns'])}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wtq", description=DESCRIPTION, epilog=EPILOG,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", help="repository root holding .wtq/ (default: search upward from cwd)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("init", help="create .wtq/ and set configuration", description="create .wtq/ and set configuration")
    p.add_argument("--base", help="branch every task worktree starts from (default: main)")
    p.add_argument("--agent", help="agent command template, e.g. 'agent-cli {brief}'")
    p.add_argument("--max-parallel", type=int, help="most tasks running at once (default: 2)")
    p.add_argument("--stall-minutes", type=float, help="stop an agent after this long without progress (default: 10)")
    p.add_argument("--max-attempts", type=int, help="attempts before a stalling task fails (default: 3)")
    p.add_argument("--verify-timeout", type=float, help="seconds the verify command may take (default: 600)")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add", help="queue tasks from brief files", description="queue tasks from brief files")
    p.add_argument("briefs", nargs="+", metavar="BRIEF")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("run", help="schedule, watch and verify until nothing is left to do", description="schedule, watch and verify until nothing is left to do")
    p.add_argument("--once", action="store_true", help="do a single pass and return; agents keep running")
    p.add_argument("--poll", type=float, default=1.0, help="seconds between passes (default: 1)")
    p.add_argument("--policy", help="capacity policy as 'module:factory' (default: allow all)")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("status", help="show every task", description="show every task")
    p.add_argument("--json", action="store_true", help="print raw task state")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("verify", help="re-run the done check of a stopped task", description="re-run the done check of a stopped task")
    p.add_argument("task")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("requeue", help="put a failed or verified task back in the queue", description="put a failed or verified task back in the queue")
    p.add_argument("task")
    p.add_argument("--reset-attempts", action="store_true", help="start the retry count again from zero")
    p.set_defaults(func=cmd_requeue)

    p = sub.add_parser("clean", help="remove worktrees of finished tasks (never with --force)", description="remove worktrees of finished tasks (never with --force)")
    p.add_argument("tasks", nargs="*", metavar="TASK", help="default: every verified or failed task")
    p.add_argument("--delete-merged-branches", action="store_true",
                   help="also delete task branches already merged into the base branch")
    p.set_defaults(func=cmd_clean)

    p = sub.add_parser("log", help="show the event log, or an agent's output with --agent", description="show the event log, or an agent's output with --agent")
    p.add_argument("task", nargs="?")
    p.add_argument("--agent", action="store_true", help="show the agent output of TASK instead")
    p.add_argument("-n", "--lines", type=int, default=50, help="how many lines (default: 50)")
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("check", help="exit 1 if changes touch paths outside a task's lease", description="exit 1 if changes touch paths outside a task's lease")
    p.add_argument("task")
    p.add_argument("--staged", action="store_true", help="check the staged changes in the current directory "
                   "(what the pre-commit hook runs) instead of the whole task branch")
    p.set_defaults(func=cmd_check)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (StateError, brief.BriefError, worktrees.GitError, ValueError) as exc:
        print(f"wtq: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("wtq: interrupted; state is on disk, run the command again to continue", file=sys.stderr)
        return 130
