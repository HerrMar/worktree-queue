#!/bin/sh
# Demo: five tasks on a throwaway repository, driven by the scripted fake agent.
#   api, docs   disjoint leases, run in parallel and both verify
#   api-tests   overlaps the api lease, so it waits until api is finished
#   flaky       goes silent on its first attempt, is stopped by the watchdog, succeeds on the second
#   liar        commits a wrong answer and prints "DONE"; its verify command refuses it
# Needs: python3 (3.10+), git (2.31+). Takes about 15 seconds. Touches nothing outside a temp dir.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
PKG=$(dirname "$HERE")
DEMO=$(mktemp -d "${TMPDIR:-/tmp}/wtq-demo.XXXXXX")
wtq() { PYTHONPATH="$PKG" python3 -m wtq --root "$DEMO/repo" "$@"; }

brief() {  # brief ID VERIFY OWNS SCRIPT  (OWNS: space-separated globs, SCRIPT: fake-agent steps)
  {
    echo "id: $1"; echo "verify: $2"; echo "owns:"
    for glob in $3; do echo "  - $glob"; done
    printf '\n## Problem\nDemo task %s.\n\n## Expected outcome\nThe file it writes exists.\n\n' "$1"
    printf '## Definition of done\n`%s` exits 0.\n\n```fake-agent\n%s\n```\n' "$2" "$4"
  } > "$DEMO/briefs/$1.md"
}

mkdir -p "$DEMO/repo" "$DEMO/briefs"
cd "$DEMO/repo"
git init -q -b main
git config user.name "Demo"; git config user.email "demo@example.invalid"; git config commit.gpgsign false
echo "demo" > README.md && git add README.md && git commit -q -m "initial"

echo "== init (stall window 0.05 min = 3 s, at most 3 agents at once)"
wtq init --base main --max-parallel 3 --stall-minutes 0.05 --max-attempts 2 \
  --agent "python3 $HERE/fake_agent.py {brief}" > /dev/null

brief api       "grep -q ok src/api/handler.txt"    "src/api/**"   "work 3
write src/api/handler.txt ok
commit api handler"
brief docs      "grep -q guide docs/guide.md"       "docs/**"      "work 2
write docs/guide.md guide
commit docs"
brief api-tests "test -f src/api/test_handler.txt"  "src/api"      "write src/api/test_handler.txt test
commit api tests"
brief flaky     "test -f scripts/tool.sh"           "scripts/**"   "say starting
hang-on-attempt 1
write scripts/tool.sh echo hi
commit tool"
brief liar      "grep -q correct config/answer.txt" "config/**"    "write config/answer.txt wrong
commit answer
say all checks pass, DONE"
wtq add "$DEMO"/briefs/api.md "$DEMO"/briefs/docs.md "$DEMO"/briefs/api-tests.md \
        "$DEMO"/briefs/flaky.md "$DEMO"/briefs/liar.md

echo; echo "== run (in the background); status after 1 s"
wtq run --poll 0.2 > "$DEMO/run.out" 2>&1 &
RUN_PID=$!
trap 'kill $RUN_PID 2>/dev/null || true' EXIT
sleep 1
wtq status

echo; echo "== waiting for the scheduler to finish"
wait $RUN_PID || true
trap - EXIT
cat "$DEMO/run.out"
wtq status

echo; echo "== what the refused agent printed (its claim is recorded, not trusted)"
wtq log liar --agent

echo; echo "== event log"
wtq log -n 40

echo; echo "== merge the two parallel tasks into main; their verify commands still pass"
git merge -q --no-edit wtq/api
git merge -q --no-edit wtq/docs
grep -q ok src/api/handler.txt && grep -q guide docs/guide.md && echo "merged state: both checks pass"

echo; echo "== clean"
wtq clean --delete-merged-branches || true
echo; echo "demo repository left in $DEMO (remove it with: rm -r $DEMO)"
