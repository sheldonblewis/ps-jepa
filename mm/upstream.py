"""The supply side of the twin: suppliers, bought materials, what each product needs, and orders.

Material stock is never stored. It is the opening stock, plus everything received, minus what
production has used, and production's total is already kept per SKU in `balance`. Recording a
day of output therefore draws down materials without a second write. When a requirement is added
or its quantity changes, what was used up to then is frozen in `used_before` and the new quantity
applies to output after `made_before`, so a recipe change never rewrites the past.

An order keeps the supplier it was placed with, so a material that changes supplier leaves the old
supplier's record and its open orders where they belong.
"""

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Any

import numpy as np

from mm.database import transaction
from mm.records import PurchaseOrder, Upstream

SCHEMA = """
CREATE TABLE supplier (id TEXT PRIMARY KEY, spend_area TEXT, orders_received INTEGER DEFAULT 0,
                       orders_late INTEGER DEFAULT 0, days_late REAL DEFAULT 0);
CREATE TABLE material (id TEXT PRIMARY KEY, supplier TEXT REFERENCES supplier, unit_cost REAL, lead_days INTEGER,
                       opening_stock REAL, received REAL DEFAULT 0);
CREATE INDEX material_supplier ON material (supplier);
CREATE TABLE bom (sku TEXT REFERENCES sku, material TEXT REFERENCES material, qty REAL,
                  made_before REAL DEFAULT 0, used_before REAL DEFAULT 0,
                  PRIMARY KEY (sku, material)) WITHOUT ROWID;
CREATE INDEX bom_material ON bom (material);
CREATE TABLE product_cost (sku TEXT PRIMARY KEY REFERENCES sku, conversion REAL) WITHOUT ROWID;
CREATE TABLE purchase_order (reference TEXT PRIMARY KEY, material TEXT REFERENCES material,
                             supplier TEXT REFERENCES supplier, ordered TEXT,
                             promised TEXT, qty REAL, received TEXT);
CREATE INDEX purchase_order_open ON purchase_order (material) WHERE received IS NULL;
CREATE INDEX purchase_order_ordered ON purchase_order (ordered);
CREATE INDEX purchase_order_received ON purchase_order (received) WHERE received IS NOT NULL;
"""

# The supplier is whoever supplies the material on the day the order is recorded.
PLACE = """
INSERT INTO purchase_order
SELECT ?1, ?2, (SELECT supplier FROM material WHERE id = ?2), ?3, ?4, ?5, ?6
"""

# Change a recipe quantity from here on: what the old quantity used so far is frozen first.
REVISE = """
UPDATE bom SET
    used_before = used_before + qty * ((SELECT made FROM balance WHERE sku = :sku) - made_before),
    made_before = (SELECT made FROM balance WHERE sku = :sku),
    qty = :qty
WHERE sku = :sku AND material = :material
"""

STOCK = """
SELECT m.id, m.supplier, m.unit_cost, m.lead_days,
       m.opening_stock + m.received
       - COALESCE(SUM(b.used_before + b.qty * (made.made - b.made_before)), 0) AS on_hand
FROM material m
LEFT JOIN bom b ON b.material = m.id
LEFT JOIN balance made ON made.sku = b.sku
{where}
GROUP BY m.id
ORDER BY m.id
"""

SUPPLIER_RECORD = """
UPDATE supplier SET
    orders_received = orders_received + t.orders,
    orders_late = orders_late + t.late,
    days_late = days_late + t.days
FROM (
    SELECT p.supplier, COUNT(*) AS orders, SUM(p.received > p.promised) AS late,
           SUM(MAX(0, julianday(p.received) - julianday(p.promised))) AS days
    FROM purchase_order p
    WHERE p.received IS NOT NULL AND {orders}
    GROUP BY p.supplier
) t
WHERE supplier.id = t.supplier
"""


# Deliver every order in `temp.arriving`: date the order, add it to the material's receipts, and
# count it in its supplier's record.
ARRIVE = (
    "UPDATE purchase_order SET received = a.received FROM temp.arriving a WHERE a.reference = purchase_order.reference",
    "UPDATE material SET received = material.received + a.qty "
    "FROM (SELECT material, SUM(qty) AS qty FROM temp.arriving GROUP BY material) a WHERE a.material = material.id",
    SUPPLIER_RECORD.format(orders="p.reference IN (SELECT reference FROM temp.arriving)"),
)


def load(db: sqlite3.Connection, upstream: Upstream) -> None:
    db.executemany("INSERT INTO supplier (id, spend_area) VALUES (?, ?)", upstream.suppliers)
    db.executemany(
        "INSERT INTO material (id, supplier, unit_cost, lead_days, opening_stock) VALUES (?, ?, ?, ?, ?)",
        upstream.materials,
    )
    db.executemany("INSERT INTO bom (sku, material, qty) VALUES (?, ?, ?)", upstream.bom)
    db.executemany("INSERT INTO product_cost VALUES (?, ?)", upstream.conversion_cost.items())
    db.executemany(PLACE, upstream.orders)
    db.execute(
        "UPDATE material SET received = r.qty FROM ("
        "    SELECT material, SUM(qty) AS qty FROM purchase_order WHERE received IS NOT NULL GROUP BY material"
        ") r WHERE r.material = material.id"
    )
    db.execute(SUPPLIER_RECORD.format(orders="TRUE"))


def place_order(db: sqlite3.Connection, order: PurchaseOrder) -> None:
    """Add an order. One that arrives already delivered is counted as received straight away."""
    if not db.execute("SELECT 1 FROM material WHERE id = ?", (order.material,)).fetchone():
        raise KeyError(f"unknown material {order.material!r}")
    if db.execute("SELECT 1 FROM purchase_order WHERE reference = ?", (order.reference,)).fetchone():
        raise ValueError(f"purchase order {order.reference!r} already exists")
    with transaction(db):
        db.execute(PLACE, order._replace(received=None))
        if order.received is not None:
            _receive(db, order.reference, order.material, order.qty, order.received)


def receive(db: sqlite3.Connection, reference: str, date: str) -> None:
    """Mark an open order as delivered in full on `date`."""
    row = db.execute("SELECT material, qty, received FROM purchase_order WHERE reference = ?", (reference,)).fetchone()
    if row is None:
        raise KeyError(f"unknown purchase order {reference!r}")
    material, qty, received = row
    if received is not None:
        raise ValueError(f"purchase order {reference!r} was already received on {received}")
    with transaction(db):
        _receive(db, reference, material, qty, date)


def absorb(db: sqlite3.Connection, orders: Iterable[PurchaseOrder]) -> tuple[int, int, str | None]:
    """Take orders from a source: add the ones not held, and deliver held ones the source shows received.

    The source is staged and applied with a few set-based statements, so a full re-export of a
    million orders costs one pass rather than a lookup per order. Returns how many orders were
    added, how many held orders were delivered, and the earliest date any of them touched.
    """
    with transaction(db):
        db.execute(
            "CREATE TEMP TABLE incoming (reference TEXT PRIMARY KEY, material TEXT, ordered TEXT, promised TEXT, "
            "qty REAL, received TEXT)"
        )
        db.executemany("INSERT OR REPLACE INTO incoming VALUES (?, ?, ?, ?, ?, ?)", orders)
        unknown = db.execute(
            "SELECT reference, material FROM incoming WHERE material NOT IN (SELECT id FROM material) LIMIT 1"
        ).fetchone()
        if unknown:
            raise KeyError(f"purchase order {unknown[0]!r} is for unknown material {unknown[1]!r}")
        db.execute(
            "CREATE TEMP TABLE fresh AS SELECT reference, ordered FROM incoming "
            "WHERE reference NOT IN (SELECT reference FROM purchase_order)"
        )
        db.execute(
            "INSERT INTO purchase_order SELECT i.reference, i.material, m.supplier, i.ordered, i.promised, i.qty, NULL "
            "FROM incoming i JOIN fresh USING (reference) JOIN material m ON m.id = i.material"
        )
        db.execute(
            "CREATE TEMP TABLE arriving AS SELECT i.reference, i.received, p.material, p.qty FROM incoming i "
            "JOIN purchase_order p USING (reference) WHERE i.received IS NOT NULL AND p.received IS NULL"
        )
        for statement in ARRIVE:
            db.execute(statement)
        added, delivered, earliest = db.execute(
            "SELECT (SELECT COUNT(*) FROM fresh), "
            "       (SELECT COUNT(*) FROM arriving WHERE reference NOT IN (SELECT reference FROM fresh)), "
            "       MIN((SELECT MIN(ordered) FROM fresh), (SELECT MIN(received) FROM arriving))"
        ).fetchone()
        for table in ("incoming", "fresh", "arriving"):
            db.execute(f"DROP TABLE temp.{table}")
    return added, delivered, earliest


def _receive(db: sqlite3.Connection, reference: str, material: str, qty: float, date: str) -> None:
    db.execute(
        "CREATE TEMP TABLE arriving AS SELECT ? AS reference, ? AS received, ? AS material, ? AS qty",
        (reference, date, material, qty),
    )
    for statement in ARRIVE:
        db.execute(statement)
    db.execute("DROP TABLE temp.arriving")


def stock(db: sqlite3.Connection, where: str = "", args: tuple = ()) -> list[sqlite3.Row]:
    return db.execute(STOCK.format(where=where), args).fetchall()


def open_orders(db: sqlite3.Connection, column: str | None = None, value: str = "") -> list[sqlite3.Row]:
    """Orders not yet delivered: all of them, or those for one `material` or placed with one `supplier`."""
    where, args = (f"AND {column} = ?", (value,)) if column else ("", ())
    return db.execute(
        "SELECT reference, material, supplier, ordered, promised, qty FROM purchase_order "
        f"WHERE received IS NULL {where} ORDER BY promised, reference",
        args,
    ).fetchall()


@dataclass(frozen=True)
class Outlook:
    """Material stock and product availability over the coming days, for the whole company.

    Arrays are indexed [material, day] and [product, day]; day 0 is tomorrow.
    """

    materials: list[str]
    products: list[str]
    material_stock: np.ndarray
    available: np.ndarray
    lost_output: np.ndarray

    def first_empty(self) -> dict[str, int | None]:
        """The first day each material cannot cover the day's planned use."""
        return dict(zip(self.materials, _first_day(self.material_stock < 0), strict=True))

    def first_short(self) -> dict[str, int | None]:
        return dict(zip(self.products, _first_day(self.available < 0), strict=True))


def _first_day(flags: np.ndarray) -> list[int | None]:
    return [int(row.argmax()) + 1 if row.any() else None for row in flags]


def outlook(
    db: sqlite3.Connection,
    positions: list[dict[str, Any]],
    as_of_ordinal: int,
    horizon_days: int,
    late_supplier: str | None = None,
    late_days: int = 0,
) -> Outlook:
    """Step the company forward a day at a time, limiting output by the materials on hand.

    Open orders arrive on their promised day, or tomorrow if that day has passed. Orders not yet
    placed are assumed to keep pace with use, but cannot arrive sooner than the material's lead
    time. `late_days` is added to both for everything from `late_supplier`. When a material runs
    short, the products that use it share what is left in proportion to their plans, and output
    lost that way is not made up later.
    """

    def delay(supplier: str) -> int:
        return late_days if supplier == late_supplier else 0

    materials = stock(db)
    material_at = {m["id"]: i for i, m in enumerate(materials)}
    product_at = {p["sku"]: i for i, p in enumerate(positions)}
    edges = db.execute("SELECT sku, material, qty FROM bom").fetchall()
    of_product = np.array([product_at[sku] for sku, _, _ in edges], dtype=int)
    of_material = np.array([material_at[material] for _, material, _ in edges], dtype=int)
    per_unit = np.array([qty for _, _, qty in edges], dtype=float)

    plan = np.array([p["production"] for p in positions], dtype=float)
    demand = np.array([p["demand"] for p in positions], dtype=float)
    planned_use = np.bincount(of_material, per_unit * plan[of_product], minlength=len(materials))

    arrivals = np.zeros((len(materials), horizon_days))
    for order in open_orders(db):
        i = material_at[order["material"]]
        day = max(1, _ordinal(order["promised"]) - as_of_ordinal) + delay(order["supplier"])
        if day <= horizon_days:
            arrivals[i, day - 1] += order["qty"]
    for i, m in enumerate(materials):
        arrivals[i, m["lead_days"] + delay(m["supplier"]) :] += planned_use[i]

    on_hand = np.array([m["on_hand"] for m in materials], dtype=float)
    available = np.array([p["factory"] + p["storage"] - p["backlog"] for p in positions], dtype=float)
    material_stock = np.empty((len(materials), horizon_days))
    availability = np.empty((len(positions), horizon_days))
    lost = np.zeros(len(positions))
    for day in range(horizon_days):
        on_hand = on_hand + arrivals[:, day]
        material_stock[:, day] = on_hand - planned_use
        covered = np.where(planned_use > 0, np.clip(on_hand / np.maximum(planned_use, 1e-12), 0.0, 1.0), 1.0)
        share = np.ones(len(positions))
        np.minimum.at(share, of_product, covered[of_material])
        made = plan * share
        on_hand = on_hand - np.bincount(of_material, per_unit * made[of_product], minlength=len(materials))
        available = available + made - demand
        availability[:, day] = available
        lost += plan - made
    return Outlook([m["id"] for m in materials], [p["sku"] for p in positions], material_stock, availability, lost)


def _ordinal(day: str) -> int:
    return date.fromisoformat(day).toordinal()
