"""Entity types, the statuses each can hold, and the rules that move a status when an event arrives."""

from __future__ import annotations

from dataclasses import dataclass, field

ANY = "*"


@dataclass
class EntityType:
    name: str
    statuses: tuple[str, ...] = ("none",)
    rules: dict[tuple[str, str], str] = field(default_factory=dict)

    def advance(self, status: str, kind: str) -> str:
        return self.rules.get((status, kind)) or self.rules.get((ANY, kind)) or status


class Schema:
    """Numbers every (type, status) pair, so one embedding table covers all of them."""

    def __init__(self, *types: EntityType, kinds: tuple[str, ...] = ()):
        self.types = {t.name: t for t in types}
        self.number = {name: n for n, name in enumerate(self.types)}
        self.label = [(t.name, status) for t in types for status in t.statuses]
        self.code = {pair: n for n, pair in enumerate(self.label)}
        self.kinds = sorted({*kinds, *(kind for t in types for _, kind in t.rules)})

    def initial(self, type: str) -> int:
        return self.code[type, self.types[type].statuses[0]]

    def advance(self, code: int, kind: str) -> int:
        type, status = self.label[code]
        return self.code[type, self.types[type].advance(status, kind)]


MANUFACTURER = Schema(
    EntityType("supplier"),
    EntityType("material"),
    EntityType("product"),
    EntityType("customer"),
    EntityType("operator"),
    EntityType(
        "purchase_order",
        ("placed", "confirmed", "shipped", "late", "received"),
        {
            ("placed", "confirm"): "confirmed",
            ("confirmed", "ship"): "shipped",
            (ANY, "overdue"): "late",
            ("received", "overdue"): "received",
            (ANY, "receive"): "received",
        },
    ),
    EntityType(
        "machine",
        ("running", "down", "in changeover"),
        {
            ("running", "fault"): "down",
            ("down", "repair"): "running",
            ("running", "changeover"): "in changeover",
            ("in changeover", "resume"): "running",
        },
    ),
    EntityType(
        "sales_order",
        ("open", "allocated", "delivered"),
        {("open", "allocate"): "allocated", (ANY, "deliver"): "delivered"},
    ),
    kinds=("place",),  # events that move no status
)
