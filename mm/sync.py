"""Bring a twin up to date from its source.

`update` takes the same records a build takes and applies only what the twin has not seen: days
after the last recorded one, products, suppliers and materials it does not know, purchase orders
with new references, and deliveries of orders it holds as open. Applying the same source twice
changes nothing the second time, so a source can simply be re-exported in full and re-read.

A fact that differs from what the twin holds (a material's supplier, cost or lead time, a recipe
quantity, a product's group or making cost) is treated as a change from now on, not a correction
of the past: the old value is kept in `superseded` with the days it held.

`update` never revises a day already recorded, so it can be pointed at a full re-export.
Corrections to past days go through `restate`, which is asked for explicitly with the range of
days to re-read.
"""

import json
import logging
import sqlite3
import time
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from mm import history, store, upstream
from mm.database import transaction
from mm.records import Canonical, Flow, Upstream

log = logging.getLogger(__name__)

ACTOR = "sync"
EVENT = "update"
MATERIAL_FACTS = ("supplier", "unit_cost", "lead_days")


def update(db: sqlite3.Connection, canonical: Canonical) -> dict[str, Any]:
    """Apply what is new in `canonical` and log a summary of it in the event log.

    The whole update is one transaction: if any part of it fails, the twin is left as it was.
    """
    started = time.perf_counter()
    with transaction(db):
        summary = _update(db, canonical)
    log.info("update through %s in %.1f s: %s", summary["through"], time.perf_counter() - started, summary)
    return summary


def _update(db: sqlite3.Connection, canonical: Canonical) -> dict[str, Any]:
    (as_of,) = db.execute("SELECT value FROM meta WHERE key = 'as_of'").fetchone()
    summary = _products(db, canonical, as_of)
    if canonical.upstream:
        summary |= _supply(db, canonical.upstream, as_of)

    days: dict[str, list[Flow]] = defaultdict(list)
    for flow in canonical.flows:
        if flow.date > as_of:
            days[flow.date].append(flow)
    for day in sorted(days):
        store.append_day(db, day, days[day])
    summary |= {"days": len(days), "flows": sum(map(len, days.values()))}

    stale = None
    if canonical.upstream:
        added, delivered, stale = upstream.absorb(db, canonical.upstream.orders)
        summary |= {"orders": added, "deliveries": delivered}
    summary["through"] = max(days, default=as_of)
    if any(value for key, value in summary.items() if key != "through"):
        # Months were summarised as their days arrived, before these orders were known.
        history.summarise_from(db, (stale or summary["through"])[:7])
        db.execute(
            "INSERT INTO event (recorded_at, actor, kind, payload, note, model_date) VALUES (?, ?, ?, ?, '', ?)",
            (datetime.now(UTC).isoformat(timespec="seconds"), ACTOR, EVENT, json.dumps(summary), summary["through"]),
        )
    return summary


def restate(db: sqlite3.Connection, canonical: Canonical) -> dict[str, Any]:
    """Replace the recorded days that `canonical` covers with its figures, and log what changed."""
    started = time.perf_counter()
    with transaction(db):
        summary = store.restate(db, canonical.flows)
        if summary["rows"]:
            db.execute(
                "INSERT INTO event (recorded_at, actor, kind, payload, note, model_date) "
                "VALUES (?, ?, 'restate', ?, '', (SELECT value FROM meta WHERE key = 'as_of'))",
                (datetime.now(UTC).isoformat(timespec="seconds"), ACTOR, json.dumps(summary)),
            )
    log.info("restated in %.1f s: %s", time.perf_counter() - started, summary)
    return summary


def _products(db: sqlite3.Connection, canonical: Canonical, as_of: str) -> dict[str, int]:
    held = dict(db.execute("SELECT id, grp FROM sku"))
    new = [sku for sku in canonical.skus if sku["id"] not in held]
    db.executemany("INSERT INTO sku VALUES (:id, :source_column, :group, :subgroup, :ton_per_unit)", new)
    db.executemany("INSERT INTO balance VALUES (?, 0, 0, 0, 0, 0, 0, 0)", [(sku["id"],) for sku in new])
    changed = 0
    for sku in canonical.skus:
        if held.get(sku["id"], sku["group"]) != sku["group"]:
            history.supersede(db, "product", sku["id"], "group", held[sku["id"]], as_of)
            db.execute("UPDATE sku SET grp = :group, subgroup = :subgroup WHERE id = :id", sku)
            changed += 1
    return {"products": len(new), "changes": changed}


def _supply(db: sqlite3.Connection, supply: Upstream, as_of: str) -> dict[str, int]:
    """Add suppliers, materials and recipe lines the twin lacks, and record the ones that changed."""
    before = db.total_changes
    db.executemany("INSERT OR IGNORE INTO supplier (id, spend_area) VALUES (?, ?)", supply.suppliers)
    suppliers = db.total_changes - before

    held = {row[0]: row[1:] for row in db.execute(f"SELECT id, {', '.join(MATERIAL_FACTS)} FROM material")}
    new = [m for m in supply.materials if m.id not in held]
    db.executemany(
        "INSERT INTO material (id, supplier, unit_cost, lead_days, opening_stock) VALUES (?, ?, ?, ?, ?)", new
    )
    changed = 0
    for material in supply.materials:
        for field, old in zip(MATERIAL_FACTS, held.get(material.id, ()), strict=False):
            if (now := getattr(material, field)) != old:
                history.supersede(db, "material", material.id, field, old, as_of)
                db.execute(f"UPDATE material SET {field} = ? WHERE id = ?", (now, material.id))
                changed += 1

    recipe = {(sku, material): qty for sku, material, qty in db.execute("SELECT sku, material, qty FROM bom")}
    for line in supply.bom:
        old = recipe.get((line.sku, line.material), 0.0)
        if line.qty != old:
            history.supersede(db, "requirement", f"{line.sku}|{line.material}", "qty", old, as_of)
            db.execute("INSERT OR IGNORE INTO bom (sku, material, qty) VALUES (?, ?, 0)", line[:2])
            db.execute(upstream.REVISE, line._asdict())
            changed += 1

    costs = dict(db.execute("SELECT sku, conversion FROM product_cost"))
    for sku, cost in supply.conversion_cost.items():
        if sku in costs and costs[sku] != cost:
            history.supersede(db, "product", sku, "conversion_cost", costs[sku], as_of)
            changed += 1
        db.execute("INSERT OR REPLACE INTO product_cost VALUES (?, ?)", (sku, cost))
    return {"suppliers": suppliers, "materials": len(new), "supply_changes": changed}
