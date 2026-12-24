"""What a stream delivers."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    time: float  # days since the history began
    stream: str
    kind: str
    entities: tuple[str, ...]
    values: tuple[float, ...] = ()
    actor: str | None = None  # the user whose action this was
