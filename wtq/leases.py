"""Path leases: what a lease glob means, when two leases overlap, which paths fall outside one.

Glob rules (deliberately small):
  * ``*``, ``?`` and ``[...]`` match within one path segment (``fnmatch`` semantics);
  * a ``**`` segment matches any number of segments, including none;
  * a pattern with no wildcard (``src/api``) covers that path and everything under it.

Overlap is decided conservatively: when two wildcard segments *might* match a common
name the leases are treated as overlapping. A false "overlap" only costs parallelism;
a false "disjoint" would let two agents edit the same file, so we never risk that.
"""
from __future__ import annotations

import fnmatch
import functools

_WILD = "*?["


def validate(pattern: str) -> str | None:
    """Return an error message for an unusable lease pattern, or None if it is fine."""
    p = pattern.strip()
    if not p:
        return "empty pattern"
    if p.startswith("/"):
        return f"{pattern!r} is absolute; lease paths are relative to the repository root"
    if ".." in p.split("/"):
        return f"{pattern!r} contains '..'"
    return None


def _segments(pattern: str) -> tuple[str, ...]:
    parts = [s for s in pattern.strip().split("/") if s not in ("", ".")]
    if not any(c in pattern for c in _WILD):
        parts.append("**")  # a plain path owns itself and everything below it
    return tuple(parts)


def _is_wild(segment: str) -> bool:
    return any(c in segment for c in _WILD)


def _literal_head(segment: str) -> str:
    return segment[: min(segment.index(c) for c in _WILD if c in segment)]


def _literal_tail(segment: str) -> str:
    return segment[max(segment.rfind(c) for c in "*?]") + 1 :]


def _segments_may_meet(a: str, b: str) -> bool:
    if not _is_wild(a):
        return fnmatch.fnmatchcase(a, b)
    if not _is_wild(b):
        return fnmatch.fnmatchcase(b, a)
    # Both wild: a common name needs compatible literal heads and tails. Anything
    # subtler is treated as a possible match (conservative).
    ha, hb, ta, tb = _literal_head(a), _literal_head(b), _literal_tail(a), _literal_tail(b)
    return (ha.startswith(hb) or hb.startswith(ha)) and (ta.endswith(tb) or tb.endswith(ta))


@functools.lru_cache(maxsize=4096)
def _patterns_meet(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    if not a or not b:
        return all(s == "**" for s in a + b)
    if a[0] == "**":
        return _patterns_meet(a[1:], b) or _patterns_meet(a, b[1:])
    if b[0] == "**":
        return _patterns_meet(a, b[1:]) or _patterns_meet(a[1:], b)
    return _segments_may_meet(a[0], b[0]) and _patterns_meet(a[1:], b[1:])


def _matches(pattern: tuple[str, ...], path: tuple[str, ...]) -> bool:
    if not pattern:
        return not path
    if pattern[0] == "**":
        return _matches(pattern[1:], path) or (bool(path) and _matches(pattern, path[1:]))
    return bool(path) and fnmatch.fnmatchcase(path[0], pattern[0]) and _matches(pattern[1:], path[1:])


def overlap(a: list[str], b: list[str]) -> list[tuple[str, str]]:
    """Pairs of patterns (one from each lease) that could match a common path."""
    return [(x, y) for x in a for y in b if _patterns_meet(_segments(x), _segments(y))]


def outside(lease: list[str], paths: list[str]) -> list[str]:
    """The paths that no pattern of the lease covers."""
    pats = [_segments(p) for p in lease]
    return [p for p in paths if not any(_matches(pat, tuple(p.split("/"))) for pat in pats)]
