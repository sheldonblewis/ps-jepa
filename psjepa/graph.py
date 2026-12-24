"""The entities and the links an update travels along."""

from __future__ import annotations

from psjepa.schema import Schema


class Graph:
    """Entities are only ever added, so a row number stays valid for good."""

    def __init__(self, schema: Schema):
        self.schema = schema
        self.ids: list[str] = []
        self.types: list[str] = []
        self.index: dict[str, int] = {}
        self.out: list[list[int]] = []
        self.into: list[list[int]] = []

    def __len__(self) -> int:
        return len(self.ids)

    def add(self, id: str, type: str) -> str:
        if id not in self.index:
            self.index[id] = len(self.ids)
            self.ids.append(id)
            self.types.append(type)
            self.out.append([])
            self.into.append([])
        return id

    def link(self, source: str, target: str) -> None:
        a, b = self.index[source], self.index[target]
        if b not in self.out[a]:
            self.out[a].append(b)
            self.into[b].append(a)

    def near(self, row: int) -> list[int]:
        return self.into[row] + self.out[row]

    def downstream(self, rows: list[int], hops: int) -> list[list[int]]:
        """The rows one link from `rows`, then two, and so on, each row once."""
        seen, layer, layers = set(rows), rows, []
        for _ in range(hops):
            layer = sorted({j for i in layer for j in self.out[i]} - seen)
            if not layer:
                break
            seen.update(layer)
            layers.append(layer)
        return layers
