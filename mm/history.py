"""What the twin keeps about the past.

The present is held in full. The past is held in two smaller forms, chosen for what a later
decision needs:

- `superseded`: a value that was true and no longer is (a material's supplier, cost or lead
  time, a recipe quantity, a product's group), with the first and last day it held and the
  moment the twin learned it had changed. The current value stays in its own table; this is everything
  it replaced. Two conflicting values are both kept, each with its dates.
- One row per calendar month for each product, material and supplier, plus the spells when a
  material was effectively out. Cumulative totals at each month end make any past day
  recoverable from that month's flows alone.

`summarise` builds one month from that month's days and the month before, so the bulk build and
the daily update run the same code. The queries at the end read these tables back for the twin.
"""

import sqlite3
from bisect import bisect_left
from datetime import UTC, datetime
from typing import Any

import numpy as np

SCHEMA = """
CREATE TABLE superseded (kind TEXT, id TEXT, field TEXT, value, valid_from TEXT, valid_to TEXT, recorded_at TEXT);
CREATE INDEX superseded_fact ON superseded (kind, id, field, valid_to);
CREATE TABLE period (id TEXT PRIMARY KEY, first TEXT, last TEXT) WITHOUT ROWID;
CREATE TABLE product_period (sku TEXT, period TEXT, production REAL, sales_order REAL, delivery REAL,
                             made REAL, issued REAL, delivered REAL, ordered REAL, lowest REAL, unit_value REAL,
                             PRIMARY KEY (sku, period)) WITHOUT ROWID;
CREATE TABLE material_period (material TEXT, period TEXT, supplier TEXT, received REAL, used REAL, on_hand REAL,
                              unit_cost REAL, low_days INTEGER, PRIMARY KEY (material, period)) WITHOUT ROWID;
CREATE TABLE supplier_period (supplier TEXT, period TEXT, orders_received INTEGER, orders_late INTEGER,
                              days_late REAL, spend REAL, open_value REAL,
                              PRIMARY KEY (supplier, period)) WITHOUT ROWID;
CREATE TABLE shortage (material TEXT, first TEXT, last TEXT, supplier TEXT,
                       PRIMARY KEY (material, first)) WITHOUT ROWID;
"""

# `made`..`ordered` are running totals at the month end. `lowest` is the lowest point of
# made - ordered within the month; adding the opening balances gives the lowest availability.
PRODUCTS = """
INSERT OR REPLACE INTO product_period
SELECT d.sku, :period, SUM(d.production), SUM(d.sales_order), SUM(d.delivery),
       COALESCE(p.made, 0) + SUM(d.production), COALESCE(p.issued, 0) + SUM(d.factory_issue),
       COALESCE(p.delivered, 0) + SUM(d.delivery), COALESCE(p.ordered, 0) + SUM(d.sales_order),
       COALESCE(p.made, 0) - COALESCE(p.ordered, 0) + MIN(d.run), v.value
FROM (
    SELECT f.sku, f.production, f.factory_issue, f.delivery, f.sales_order,
           SUM(f.production - f.sales_order) OVER (PARTITION BY f.sku ORDER BY f.date) AS run
    FROM sku s CROSS JOIN flow f ON f.sku = s.id AND f.date BETWEEN :first AND :last
) d
JOIN unit_value v ON v.sku = d.sku
LEFT JOIN product_period p ON p.sku = d.sku AND p.period = :previous
GROUP BY d.sku
"""

UNIT_VALUE = """
CREATE VIEW unit_value AS
SELECT s.id AS sku,
       COALESCE((SELECT conversion FROM product_cost c WHERE c.sku = s.id), 0)
       + COALESCE((SELECT SUM(b.qty * m.unit_cost) FROM bom b JOIN material m ON m.id = b.material
                   WHERE b.sku = s.id), 0) AS value
FROM sku s;
"""

# Every recipe line in force at some point in the month, current or since replaced, with the
# first and last day it applied.
REQUIREMENTS = """
SELECT b.sku, b.material, b.qty,
       COALESCE((SELECT date(MAX(valid_to), '+1 day') FROM superseded
                 WHERE kind = 'requirement' AND id = b.sku || '|' || b.material), '') AS first,
       '9999' AS last
FROM bom b
UNION ALL
SELECT substr(id, 1, instr(id, '|') - 1), substr(id, instr(id, '|') + 1), value, valid_from, valid_to
FROM superseded WHERE kind = 'requirement' AND valid_to >= :first
"""

SUPPLIERS = """
INSERT OR REPLACE INTO supplier_period
SELECT s.id, :period, COALESCE(r.orders, 0), COALESCE(r.late, 0), COALESCE(r.days, 0), COALESCE(r.spend, 0),
       COALESCE(p.open_value, 0) + COALESCE(o.placed, 0) - COALESCE(r.spend, 0)
FROM supplier s
LEFT JOIN (
    SELECT po.supplier, COUNT(*) AS orders, SUM(po.received > po.promised) AS late,
           SUM(MAX(0, julianday(po.received) - julianday(po.promised))) AS days, SUM(po.qty * m.unit_cost) AS spend
    FROM purchase_order po JOIN material m ON m.id = po.material
    WHERE po.received BETWEEN :first AND :last GROUP BY po.supplier
) r ON r.supplier = s.id
LEFT JOIN (
    SELECT po.supplier, SUM(po.qty * m.unit_cost) AS placed
    FROM purchase_order po JOIN material m ON m.id = po.material
    WHERE po.ordered BETWEEN :first AND :last GROUP BY po.supplier
) o ON o.supplier = s.id
LEFT JOIN supplier_period p ON p.supplier = s.id AND p.period = :previous
"""


def supersede(db: sqlite3.Connection, kind: str, id: str, field: str, old: Any, last: str) -> None:
    """Record that `old` last held on `last`. It held from the day after the previous change, or from the start."""
    since = db.execute(
        "SELECT COALESCE(date(MAX(valid_to), '+1 day'), (SELECT value FROM meta WHERE key = 'history_start')) "
        "FROM superseded WHERE kind = ? AND id = ? AND field = ?",
        (kind, id, field),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO superseded VALUES (?, ?, ?, ?, ?, ?, ?)",
        (kind, id, field, old, since, last, datetime.now(UTC).isoformat(timespec="seconds")),
    )


def summarise_from(db: sqlite3.Connection, month: str = "") -> None:
    """Rebuild every month from `month` on, in order, since each starts from the one before."""
    months = db.execute("SELECT DISTINCT substr(date, 1, 7) FROM day WHERE date >= ? ORDER BY 1", (month,))
    for (each,) in months.fetchall():
        summarise(db, each)


def summarise(db: sqlite3.Connection, month: str) -> None:
    """Rebuild one month's rows from its recorded days and the month before."""
    days = [d for (d,) in db.execute("SELECT date FROM day WHERE date LIKE ? ORDER BY date", (month + "-%",))]
    previous = db.execute("SELECT MAX(id) FROM period WHERE id < ?", (month,)).fetchone()[0]
    span = {"period": month, "previous": previous, "first": days[0], "last": days[-1]}
    db.execute("INSERT OR REPLACE INTO period VALUES (:period, :first, :last)", span)
    db.execute(PRODUCTS, span)
    if db.execute("SELECT EXISTS (SELECT 1 FROM material)").fetchone()[0]:
        _materials(db, span, days)
        db.execute(SUPPLIERS, span)


def _materials(db: sqlite3.Connection, span: dict[str, Any], days: list[str]) -> None:
    """Each material's stock through the month, day by day, from receipts and what output used."""
    materials = db.execute(
        "SELECT m.id, m.supplier, m.unit_cost, COALESCE(p.on_hand, m.opening_stock) "
        "FROM material m LEFT JOIN material_period p ON p.material = m.id AND p.period = :previous ORDER BY m.id",
        span,
    ).fetchall()
    at = {m[0]: i for i, m in enumerate(materials)}
    day_at = {day: i for i, day in enumerate(days)}

    made = db.execute(
        "SELECT f.sku, f.date, f.production FROM (SELECT DISTINCT sku FROM bom) b "
        "CROSS JOIN flow f ON f.sku = b.sku AND f.date BETWEEN :first AND :last",
        span,
    ).fetchall()
    product_at = {sku: i for i, sku in enumerate(dict.fromkeys(sku for sku, _, _ in made))}
    output = np.zeros((len(product_at), len(days)))
    for sku, day, units in made:
        output[product_at[sku], day_at[day]] = units

    lines = [line for line in db.execute(REQUIREMENTS, span) if line[0] in product_at]
    used = np.zeros((len(materials), len(days)))
    if lines:
        sku_of = np.array([product_at[sku] for sku, *_ in lines])
        material_of = np.array([at[material] for _, material, *_ in lines])
        qty = np.array([line[2] for line in lines], dtype=float)
        # Most lines are in force all month; only those that changed need a per-day mask.
        firsts = np.array([line[3] for line in lines])
        lasts = np.array([line[4] for line in lines])
        in_force = (firsts[:, None] <= np.array(days)) & (np.array(days) <= lasts[:, None])
        np.add.at(used, material_of, qty[:, None] * output[sku_of] * in_force)

    received = np.zeros((len(materials), len(days)))
    arrivals = db.execute(
        "SELECT material, received, SUM(qty) FROM purchase_order WHERE received BETWEEN :first AND :last GROUP BY 1, 2",
        span,
    )
    for material, day, qty in arrivals:
        # A delivery dated on a day with no recorded flows counts on the next recorded day.
        received[at[material], min(bisect_left(days, day), len(days) - 1)] += qty

    start = np.array([m[3] for m in materials], dtype=float)
    path = start[:, None] + np.cumsum(received - used, axis=1)
    low = (used.sum(axis=1, keepdims=True) > 0) & (path < used.mean(axis=1, keepdims=True))
    db.executemany(
        "INSERT OR REPLACE INTO material_period VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (m[0], span["period"], m[1], received[i].sum(), used[i].sum(), path[i, -1], m[2], int(low[i].sum()))
            for i, m in enumerate(materials)
        ],
    )
    db.execute("DELETE FROM shortage WHERE first BETWEEN :first AND :last", span)
    db.executemany(
        "INSERT INTO shortage VALUES (?, ?, ?, ?)",
        [(m[0], days[a], days[b], m[1]) for i, m in enumerate(materials) for a, b in _runs(low[i])],
    )


def _runs(flags: np.ndarray) -> list[tuple[int, int]]:
    """First and last index of each unbroken run of true values."""
    edges = np.flatnonzero(np.diff(np.concatenate(([0], flags.astype(int), [0]))))
    return [(int(a), int(b) - 1) for a, b in zip(edges[::2], edges[1::2], strict=True)]


def totals_at(db: sqlite3.Connection, sku: str, day: str) -> tuple[float, float, float, float]:
    """A product's running totals (made, issued, delivered, ordered) at the end of `day`."""
    row = db.execute(
        "SELECT COALESCE(p.made, 0) + f.made, COALESCE(p.issued, 0) + f.issued, "
        "       COALESCE(p.delivered, 0) + f.delivered, COALESCE(p.ordered, 0) + f.ordered "
        "FROM (SELECT COALESCE(SUM(production), 0) AS made, COALESCE(SUM(factory_issue), 0) AS issued, "
        "             COALESCE(SUM(delivery), 0) AS delivered, COALESCE(SUM(sales_order), 0) AS ordered "
        "      FROM flow WHERE sku = :sku AND date BETWEEN :month || '-01' AND :day) f "
        "LEFT JOIN product_period p ON p.sku = :sku "
        "     AND p.period = (SELECT MAX(id) FROM period WHERE id < :month)",
        {"sku": sku, "day": day, "month": day[:7]},
    ).fetchone()
    return tuple(row)


def spells(db: sqlite3.Connection, where: str, args: tuple) -> list[dict[str, Any]]:
    """Shortages matching `where`, with spells that run across a month end joined into one."""
    joined: list[dict[str, Any]] = []
    days = [d for (d,) in db.execute("SELECT date FROM day ORDER BY date")]
    position = {day: i for i, day in enumerate(days)}
    next_day = dict(zip(days, days[1:], strict=False))
    for material, first, last, supplier in db.execute(
        f"SELECT material, first, last, supplier FROM shortage WHERE {where} ORDER BY material, first", args
    ):
        before = joined[-1] if joined else None
        if before and before["material"] == material and next_day.get(before["last"]) == first:
            before["last"] = last
        else:
            joined.append({"material": material, "first": first, "last": last, "supplier": supplier})
    for spell in joined:
        spell["days"] = position[spell["last"]] - position[spell["first"]] + 1
    return sorted(joined, key=lambda s: (s["first"], s["material"]))


# Stock and availability add the inferred opening balances to the running totals at each month end.
REPORTS = {
    "product": """
        SELECT p.period AS month, p.production, p.sales_order AS demand, p.delivery AS delivered,
               p.made - p.delivered - b.factory_low - b.storage_low AS stock_end_units,
               p.made - p.ordered - b.factory_low - b.storage_low + b.backlog_low AS available_end_units,
               p.lowest - b.factory_low - b.storage_low + b.backlog_low AS lowest_available_units,
               p.unit_value
        FROM product_period p JOIN balance b ON b.sku = p.sku
        WHERE p.sku = :id ORDER BY p.period DESC LIMIT :months""",
    "material": """
        SELECT period AS month, supplier, received, used, on_hand AS on_hand_end_units, unit_cost,
               on_hand * unit_cost AS stock_value, low_days
        FROM material_period WHERE material = :id ORDER BY period DESC LIMIT :months""",
    "supplier": """
        SELECT period AS month, orders_received, orders_late,
               CASE WHEN orders_late THEN days_late / orders_late END AS avg_days_late_when_late,
               spend, open_value AS open_order_value
        FROM supplier_period WHERE supplier = :id ORDER BY period DESC LIMIT :months""",
    "company": """
        SELECT p.id AS month, g.production, g.demand, g.finished_goods,
               COALESCE(m.materials, 0) AS materials_on_hand, COALESCE(s.open_orders, 0) AS open_purchase_orders,
               COALESCE(s.orders_received, 0) AS orders_received, COALESCE(s.orders_late, 0) AS orders_late,
               COALESCE(m.low_days, 0) AS material_low_days
        FROM period p
        JOIN (SELECT q.period, SUM(q.production) AS production, SUM(q.sales_order) AS demand,
                     SUM((q.made - q.delivered - b.factory_low - b.storage_low) * q.unit_value) AS finished_goods
              FROM product_period q JOIN balance b ON b.sku = q.sku GROUP BY q.period) g ON g.period = p.id
        LEFT JOIN (SELECT period, SUM(on_hand * unit_cost) AS materials, SUM(low_days) AS low_days
                   FROM material_period GROUP BY period) m ON m.period = p.id
        LEFT JOIN (SELECT period, SUM(open_value) AS open_orders, SUM(orders_received) AS orders_received,
                          SUM(orders_late) AS orders_late
                   FROM supplier_period GROUP BY period) s ON s.period = p.id
        WHERE :id = '' ORDER BY p.id DESC LIMIT :months""",
}

# A recipe line is filed under "sku|material", so it belongs to both its product and its material.
# A supplier's changes are the materials it used to supply.
CHANGES_TO = {
    "product": "(kind = 'product' AND id = :id) OR (kind = 'requirement' AND substr(id, 1, instr(id, '|') - 1) = :id)",
    "material": "(kind = 'material' AND id = :id) OR (kind = 'requirement' AND substr(id, instr(id, '|') + 1) = :id)",
    "supplier": "kind = 'material' AND field = 'supplier' AND value = :id",
}

ALLOCATION_BY_SUPPLIER = """
SELECT s.supplier, COALESCE(m.value, 0) AS materials_on_hand, s.open_value AS open_purchase_orders,
       s.spend AS received_this_month
FROM supplier_period s
LEFT JOIN (SELECT supplier, SUM(on_hand * unit_cost) AS value FROM material_period
           WHERE period = ?1 GROUP BY supplier) m ON m.supplier = s.supplier
WHERE s.period = ?1
ORDER BY COALESCE(m.value, 0) + s.open_value DESC
"""

ALLOCATION_BY_GROUP = """
SELECT k.grp AS 'group', SUM((p.made - p.delivered - b.factory_low - b.storage_low) * p.unit_value) AS finished_goods
FROM product_period p JOIN balance b ON b.sku = p.sku JOIN sku k ON k.id = p.sku
WHERE p.period = ?1 GROUP BY k.grp ORDER BY 2 DESC
"""
