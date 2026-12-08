id: hello
verify: grep -q "hello, world" src/hello.txt
owns:
  - src/hello.txt

## Problem
The project has no greeting.

## Expected outcome
`src/hello.txt` contains the greeting.

## Definition of done
`grep -q "hello, world" src/hello.txt` exits 0 at the task's final commit.

The fake agent follows these steps; a real agent would read the sections above instead.

```fake-agent
say writing the greeting
write src/hello.txt hello, world
commit add greeting
```
