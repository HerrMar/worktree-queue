#!/usr/bin/env python3
"""A scripted stand-in for a coding agent, for the demo and the tests. No model, no network.

Usage: fake_agent.py BRIEF   (run with the task worktree as the current directory)

It executes the steps in the brief's ```fake-agent block, one per line:
    say TEXT                  print TEXT (counts as progress)
    write PATH TEXT           write TEXT to PATH ('\\n' becomes a newline)
    commit MESSAGE            git add -A && git commit (pre-commit hook runs)
    commit-no-verify MESSAGE  the same, skipping hooks (an agent ignoring the rules)
    work SECONDS              print a line every 0.2 s for SECONDS
    hang                      print nothing and never finish
    hang-on-attempt N         hang only when WTQ_ATTEMPT is N
    exit CODE                 stop here with CODE
"""
import os
import re
import subprocess
import sys
import time


def steps(brief_text):
    block = re.search(r"```fake-agent\n(.*?)```", brief_text, re.S)
    return [line.strip() for line in (block.group(1) if block else "").splitlines() if line.strip()]


def git_commit(message, verify=True):
    subprocess.run(["git", "add", "-A"], check=True)
    cmd = ["git", "commit", "-q", "-m", message] + ([] if verify else ["--no-verify"])
    if subprocess.run(cmd).returncode != 0:
        print(f"fake-agent: commit refused: {message}", flush=True)
        sys.exit(1)


def main(brief_path):
    attempt = os.environ.get("WTQ_ATTEMPT", "1")
    with open(brief_path, encoding="utf-8") as handle:
        script = steps(handle.read())
    for step in script:
        verb, _, rest = step.partition(" ")
        if verb == "say":
            print(rest, flush=True)
        elif verb == "write":
            path, _, text = rest.partition(" ")
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text.replace("\\n", "\n") + "\n")
        elif verb in ("commit", "commit-no-verify"):
            git_commit(rest, verify=verb == "commit")
        elif verb == "work":
            end = time.monotonic() + float(rest)
            while time.monotonic() < end:
                print("working...", flush=True)
                time.sleep(0.2)
        elif verb == "hang" or (verb == "hang-on-attempt" and rest == attempt):
            while True:
                time.sleep(60)
        elif verb == "exit":
            sys.exit(int(rest))
        elif verb != "hang-on-attempt":
            print(f"fake-agent: unknown step {step!r}", flush=True)
            sys.exit(2)
    print("DONE", flush=True)  # what a real agent might claim; wtq ignores it


if __name__ == "__main__":
    main(sys.argv[1])
