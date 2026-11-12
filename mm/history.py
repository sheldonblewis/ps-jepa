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
the daily update run the same code.
"""

import sqlite3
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


def value_on(db: sqlite3.Connection, kind: str, id: str, field: str, day: str, current: Any) -> Any:
    """What a fact was on `day`: the superseded value covering that day, or the current one."""
    row = db.execute(
        "SELECT value FROM superseded WHERE kind = ? AND id = ? AND field = ? AND valid_to >= ? "
        "ORDER BY valid_to LIMIT 1",
        (kind, id, field, day),
    ).fetchone()
    return row[0] if row else current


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

    output: dict[str, np.ndarray] = {}
    made = db.execute(
        "SELECT f.sku, f.date, f.production FROM (SELECT DISTINCT sku FROM bom) b "
        "CROSS JOIN flow f ON f.sku = b.sku AND f.date BETWEEN :first AND :last",
        span,
    )
    for sku, day, units in made:
        output.setdefault(sku, np.zeros(len(days)))[day_at[day]] = units

    used = np.zeros((len(materials), len(days)))
    for sku, material, qty, first, last in db.execute(REQUIREMENTS, span):
        if sku in output:
            in_force = np.array([first <= day <= last for day in days])
            used[at[material]] += qty * output[sku] * in_force

    received = np.zeros((len(materials), len(days)))
    arrivals = db.execute(
        "SELECT material, received, SUM(qty) FROM purchase_order WHERE received BETWEEN :first AND :last GROUP BY 1, 2",
        span,
    )
    for material, day, qty in arrivals:
        # A delivery dated on a day with no recorded flows counts on the next recorded day.
        received[at[material], min((i for d, i in day_at.items() if d >= day), default=len(days) - 1)] += qty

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
        "      FROM flow WHERE sku = :sku AND date BETWEEN :month || '-00' AND :day) f "
        "LEFT JOIN product_period p ON p.sku = :sku "
        "     AND p.period = (SELECT MAX(id) FROM period WHERE id < :month)",
        {"sku": sku, "day": day, "month": day[:7]},
    ).fetchone()
    return tuple(row)


def spells(db: sqlite3.Connection, where: str, args: tuple) -> list[dict[str, Any]]:
    """Shortages matching `where`, with spells that run across a month end joined into one."""
    joined: list[dict[str, Any]] = []
    days = [d for (d,) in db.execute("SELECT date FROM day ORDER BY date")]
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
        spell["days"] = days.index(spell["last"]) - days.index(spell["first"]) + 1
    return sorted(joined, key=lambda s: (s["first"], s["material"]))
