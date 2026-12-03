"""Policy decision: block beats redact beats log (FR-10)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Literal

Decision = Literal["allow", "log", "redact", "block"]


def decide(found: Iterable[str], policy: Mapping[str, str]) -> Decision:
    actions = {policy[data_type] for data_type in found}
    if "block" in actions:
        return "block"
    if "redact" in actions:
        return "redact"
    if "log" in actions:
        return "log"
    return "allow"
