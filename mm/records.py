"""The records every source is reduced to before the twin is built or updated.

A source is anything that can produce a `Canonical`: the SupplyGraph files, a directory of
exported tables, or a generator. Nothing downstream knows which it was.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, NamedTuple


class Flow(NamedTuple):
    """One product's movements on one day, in units."""

    sku: str
    date: str
    production: float = 0.0
    factory_issue: float = 0.0
    delivery: float = 0.0
    sales_order: float = 0.0


class Supplier(NamedTuple):
    id: str
    spend_area: str = ""


class Material(NamedTuple):
    id: str
    supplier: str
    unit_cost: float
    lead_days: int
    opening_stock: float


class Requirement(NamedTuple):
    """Units of `material` used to make one unit of `sku`."""

    sku: str
    material: str
    qty: float


class PurchaseOrder(NamedTuple):
    """An order for one material. `reference` is the source system's own number for it."""

    reference: str
    material: str
    ordered: str
    promised: str
    qty: float
    received: str | None = None


@dataclass
class Upstream:
    """The supply side: who supplies what, what each product needs, and what is on order."""

    suppliers: list[Supplier] = field(default_factory=list)
    materials: list[Material] = field(default_factory=list)
    bom: list[Requirement] = field(default_factory=list)
    orders: Iterable[PurchaseOrder] = field(default_factory=list)
    conversion_cost: dict[str, float] = field(default_factory=dict)


@dataclass
class Canonical:
    """`flows` and `upstream.orders` may be generators; everything else is small."""

    skus: list[dict[str, Any]] = field(default_factory=list)
    locations: list[dict[str, Any]] = field(default_factory=list)
    flows: Iterable[Flow] = field(default_factory=list)
    data_issues: list[str] = field(default_factory=list)
    source: str = ""
    upstream: Upstream | None = None
