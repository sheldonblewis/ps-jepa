"""Bring a twin up to date from its source.

`update` takes the same records a build takes and applies only what the twin has not seen: days
after the last recorded one, products, suppliers and materials it does not know, purchase orders
with new references, and deliveries of orders it holds as open. Applying the same source twice
changes nothing the second time, so a source can simply be re-exported in full and re-read.

History is not revised: a changed figure for a day already recorded is ignored. A day is taken as
complete the first time it appears, so a source should hold closed days only.
"""

import json
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from mm import store, upstream
from mm.records import Canonical, Flow, Upstream

ACTOR = "sync"
EVENT = "update"


def update(db: sqlite3.Connection, canonical: Canonical) -> dict[str, Any]:
    """Apply what is new in `canonical` and log a summary of it in the event log."""
    (as_of,) = db.execute("SELECT value FROM meta WHERE key = 'as_of'").fetchone()
    summary = {"products": _new_products(db, canonical)}
    if canonical.upstream:
        summary |= _new_supply(db, canonical.upstream)

    days: dict[str, list[Flow]] = defaultdict(list)
    for flow in canonical.flows:
        if flow.date > as_of:
            days[flow.date].append(flow)
    for day in sorted(days):
        store.append_day(db, day, days[day])
    summary |= {"days": len(days), "flows": sum(map(len, days.values()))}

    if canonical.upstream:
        added, delivered = upstream.absorb(db, canonical.upstream.orders)
        summary |= {"orders": added, "deliveries": delivered}
    summary["through"] = max(days, default=as_of)
    if any(value for key, value in summary.items() if key != "through"):
        with db:
            db.execute(
                "INSERT INTO event (recorded_at, actor, kind, payload, note) VALUES (?, ?, ?, ?, '')",
                (datetime.now(UTC).isoformat(timespec="seconds"), ACTOR, EVENT, json.dumps(summary)),
            )
    return summary


def _new_products(db: sqlite3.Connection, canonical: Canonical) -> int:
    known = {sku for (sku,) in db.execute("SELECT id FROM sku")}
    new = [sku for sku in canonical.skus if sku["id"] not in known]
    with db:
        db.executemany("INSERT INTO sku VALUES (:id, :source_column, :group, :subgroup, :ton_per_unit)", new)
        db.executemany("INSERT INTO balance VALUES (?, 0, 0, 0, 0, 0, 0, 0)", [(sku["id"],) for sku in new])
    return len(new)


def _new_supply(db: sqlite3.Connection, supply: Upstream) -> dict[str, int]:
    """Add suppliers, materials and requirements the twin does not have."""
    before = db.total_changes
    with db:
        db.executemany("INSERT OR IGNORE INTO supplier (id, spend_area) VALUES (?, ?)", supply.suppliers)
        suppliers = db.total_changes - before
        db.executemany(
            "INSERT OR IGNORE INTO material (id, supplier, unit_cost, lead_days, opening_stock) VALUES (?, ?, ?, ?, ?)",
            supply.materials,
        )
        materials = db.total_changes - before - suppliers
        db.executemany("INSERT OR IGNORE INTO bom SELECT ?1, ?2, ?3, made FROM balance WHERE sku = ?1", supply.bom)
        db.executemany("INSERT OR IGNORE INTO product_cost VALUES (?, ?)", supply.conversion_cost.items())
    return {"suppliers": suppliers, "materials": materials}
