"""Capacity policy hook: a place to decide whether one more agent may start right now.

The scheduler already enforces `max_parallel` and path leases. A policy adds any other
reason to hold a start (time of day, machine load, a shared budget). Plug one in with
`wtq run --policy package.module:factory`; the factory is called with no arguments.
"""
from __future__ import annotations

import importlib
from typing import Protocol


class CapacityPolicy(Protocol):
    def may_start(self, task: dict, running: list[dict]) -> tuple[bool, str]:
        """Return (allowed, reason). The reason is shown in `wtq status` when not allowed."""


class AllowAll:
    """The default: no limit beyond max_parallel and leases."""

    def may_start(self, task: dict, running: list[dict]) -> tuple[bool, str]:
        return True, ""


def load(spec: str | None) -> CapacityPolicy:
    if not spec:
        return AllowAll()
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise ValueError(f"policy {spec!r} must look like 'package.module:factory'")
    try:
        factory = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise ValueError(f"cannot load policy {spec!r}: {exc}") from None
    policy = factory()
    if not callable(getattr(policy, "may_start", None)):
        raise ValueError(f"policy {spec!r} produced an object without may_start(task, running)")
    return policy
