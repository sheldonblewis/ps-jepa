"""The state itself: one row per entity, holding a status set by rule and a learned latent."""

from __future__ import annotations

from collections.abc import Callable, Iterable

import torch
from torch import Tensor

from psjepa.graph import Graph
from psjepa.schema import Schema


class Transitions:
    """How often each status followed each other one, by entity type and by any entity sharing the event."""

    def __init__(self, schema: Schema):
        self.schema = schema
        self.counts: dict[object, Tensor] = {}

    def observe(self, before: int, after: int, sharing: Iterable[str] = ()) -> None:
        type = self.schema.label[before][0]
        size, first = len(self.schema.types[type].statuses), self.schema.initial(type)
        for key in (type, *((type, other) for other in sharing)):
            self.counts.setdefault(key, torch.zeros(size, size))[before - first, after - first] += 1

    def matrix(self, type: str, sharing: str | None = None, steps: int = 1) -> Tensor:
        size = len(self.schema.types[type].statuses)
        counts = self.counts.get((type, sharing) if sharing else type, torch.zeros(size, size))
        return torch.linalg.matrix_power(counts / counts.sum(1, keepdim=True).clamp(min=1), steps)

    def copy(self) -> Transitions:
        other = Transitions(self.schema)
        other.counts = {key: counts.clone() for key, counts in self.counts.items()}
        return other


class WorldState:
    """Rows are replaced, never edited, so a snapshot shares them and stays fixed while the state moves on."""

    def __init__(self, graph: Graph, origin: Callable[[str], Tensor]):
        self.graph = graph
        self.origin = origin
        self.status: list[int] = []
        self.latent: dict[int, Tensor] = {}
        self.touched: dict[int, float] = {}
        self.transitions = Transitions(graph.schema)
        self.version = 0

    def row(self, id: str) -> int:
        row = self.graph.index[id]
        for new in range(len(self.status), len(self.graph)):
            self.status.append(self.graph.schema.initial(self.graph.types[new]))
        return row

    def read(self, row: int) -> Tensor:
        """An entity no event has reached yet has the latent its type starts with."""
        return self.latent[row] if row in self.latent else self.origin(self.graph.types[row])

    def since(self, row: int, time: float) -> float:
        return time - self.touched.get(row, time)

    def advance(self, row: int, kind: str, sharing: Iterable[str] = ()) -> None:
        before = self.status[row]
        self.status[row] = self.graph.schema.advance(before, kind)
        self.transitions.observe(before, self.status[row], sharing)

    def write(self, rows: dict[int, Tensor], time: float) -> None:
        for row in rows:
            self.touched[row] = time
        self.latent.update(rows)
        self.version += 1

    def snapshot(self) -> WorldState:
        copy = WorldState(self.graph, self.origin)
        copy.status, copy.latent, copy.touched = list(self.status), dict(self.latent), dict(self.touched)
        copy.transitions, copy.version = self.transitions.copy(), self.version
        return copy

    def detach(self) -> None:
        self.latent = {row: latent.detach() for row, latent in self.latent.items()}
