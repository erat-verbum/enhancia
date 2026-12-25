"""External-work actions emitted by the engine and consumed by the runtime."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Action:
    kind: str
    key: tuple[Any, ...]
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ActionResult:
    ok: bool
    value: Any = None
    error: str | None = None
    error_kind: str = "other"  # unreachable | rejected | capability | cancelled | other
