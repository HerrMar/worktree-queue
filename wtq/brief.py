"""Task briefs: a few header fields followed by Markdown sections.

    id: add-greeting                 (optional; defaults to the file name)
    verify: python -m unittest -q    (shell command, run in a clean checkout)
    owns:
      - src/greeting.py
      - tests/test_greeting.py

    ## Problem
    ## Expected outcome
    ## Definition of done

The header ends at the first line that starts with '#'.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import leases

FIELDS = ("id", "owns", "verify")
SECTIONS = ("problem", "expected outcome", "definition of done")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")  # also a valid git branch component


class BriefError(ValueError):
    pass


@dataclass
class Brief:
    id: str
    owns: list[str]
    verify: str
    sections: dict[str, str] = field(default_factory=dict)


def _parse_header(lines: list[str]) -> dict:
    fields: dict = {}
    key = None
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("- "):
            if key is None:
                raise BriefError(f"line {number}: list item without a 'key:' line above it")
            if not isinstance(fields[key], list):
                raise BriefError(f"line {number}: list item under {key!r}, which already has a value on its own line")
            fields[key].append(stripped[2:].strip())
            continue
        if ":" not in stripped:
            raise BriefError(f"line {number}: expected 'key: value' or '  - item', got {stripped!r}")
        key, value = (s.strip() for s in stripped.split(":", 1))
        key = key.lower()
        if key not in FIELDS:
            raise BriefError(f"line {number}: unknown field {key!r} (known: {', '.join(FIELDS)})")
        if key in fields:
            raise BriefError(f"line {number}: field {key!r} given twice")
        fields[key] = value if value else []
    return fields


def _parse_sections(lines: list[str]) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in lines:
        heading = re.match(r"^##\s+(.+?)\s*$", line)
        if heading:
            current = heading.group(1).lower()
            sections[current] = []
        elif current is not None:
            sections[current].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def parse(text: str, default_id: str) -> Brief:
    lines = text.splitlines()
    split = next((i for i, line in enumerate(lines) if line.startswith("#")), len(lines))
    fields = _parse_header(lines[:split])
    sections = _parse_sections(lines[split:])

    task_id = fields.get("id") or default_id
    if not isinstance(task_id, str) or not ID_RE.match(task_id):
        raise BriefError(f"task id {task_id!r} must be lowercase letters, digits, '_' or '-'")
    owns = fields.get("owns")
    if not isinstance(owns, list) or not owns:
        raise BriefError("'owns:' must list at least one path or glob, one '  - item' per line")
    for pattern in owns:
        problem = leases.validate(pattern)
        if problem:
            raise BriefError(f"owns: {problem}")
    verify = fields.get("verify")
    if not isinstance(verify, str) or not verify:
        raise BriefError("'verify:' must give a shell command on the same line")
    missing = [s for s in SECTIONS if not sections.get(s)]
    if missing:
        raise BriefError("missing or empty sections: " + ", ".join(f"'## {s.capitalize()}'" for s in missing))
    return Brief(task_id, owns, verify, sections)


def load(path: Path) -> Brief:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise BriefError(f"cannot read brief {path}: {exc.strerror}") from None
    try:
        return parse(text, Path(path).stem.lower())
    except BriefError as exc:
        raise BriefError(f"{path}: {exc}") from None
