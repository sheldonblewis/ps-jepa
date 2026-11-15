"""The manufacturer model: positions, capacity, projections, supply, and a shared decision log.

Every figure is defined in `mm/handbook.py`. Reads come from the running balances kept by
`mm.store`, so their cost does not depend on the length of the history.
"""

import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np

from mm import history, store, upstream
from mm.database import connect, transaction
from mm.plan import Plan
from mm.records import Flow, PurchaseOrder
from mm.store import WINDOW_DAYS

EVENT_KINDS = ("accept_order", "close_order", "production_change", "downtime", "note")
ORDER_OUTCOMES = ("booked", "cancelled")
DEFAULT_PATHS = 2000

POSITIONS = """
SELECT s.id AS sku, s.grp, s.ton_per_unit,
       b.made - b.issued - b.factory_low AS factory,
       b.issued - b.delivered - b.storage_low AS storage,
       b.ordered - b.delivered - b.backlog_low + COALESCE(a.qty, 0) AS backlog,
       COALESCE(a.qty, 0) AS accepted,
       r.demand, r.production
FROM sku s
JOIN balance b ON b.sku = s.id
JOIN (
    SELECT sku, AVG(sales_order) AS demand, AVG(production) AS production
    FROM flow
    WHERE sku IN (SELECT id FROM sku WHERE {column} = :value) AND date >= :since
    GROUP BY sku
) r ON r.sku = s.id
LEFT JOIN (
    SELECT payload ->> '$.sku' AS sku, SUM(payload ->> '$.qty') AS qty
    FROM event
    WHERE kind = 'accept_order'
      AND id NOT IN (SELECT payload ->> '$.order' FROM event WHERE kind = 'close_order')
    GROUP BY 1
) a ON a.sku = s.id
WHERE s.{column} = :value
ORDER BY s.id
"""


class Twin:
    def __init__(self, path: Path | str, *, readonly: bool = False):
        self.db = connect(path, readonly=readonly)
        self.db.row_factory = sqlite3.Row

    def close(self) -> None:
        self.db.close()

    def meta(self, key: str) -> str:
        return self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]

    def assumption(self, key: str) -> float | None:
        row = self.db.execute("SELECT value FROM assumption WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def skus(self, group: str | None = None) -> list[dict[str, Any]]:
        where, args = ("WHERE grp=?", (group,)) if group else ("", ())
        return [dict(r) for r in self.db.execute(f"SELECT * FROM sku {where} ORDER BY id", args)]

    def events(self, kind: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        where, args = ("WHERE kind=?", (kind,)) if kind else ("", ())
        rows = [
            dict(r) | {"payload": json.loads(r["payload"])}
            for r in self.db.execute(f"SELECT * FROM event {where} ORDER BY id", args)
        ]
        return rows[-limit:] if limit else rows

    def append_day(self, date: str, flows: Iterable[Flow]) -> None:
        store.append_day(self.db, date, flows)

    def _window_start(self) -> str:
        """The first day of the trailing window that rates are averaged over."""
        dates = self.db.execute("SELECT date FROM day ORDER BY date DESC LIMIT ?", (WINDOW_DAYS,)).fetchall()
        return dates[-1][0]

    def _positions(self, column: str, value: str) -> list[sqlite3.Row]:
        """Unrounded positions for one SKU (`column="id"`) or a whole group (`column="grp"`)."""
        rows = self.db.execute(POSITIONS.format(column=column), {"value": value, "since": self._window_start()})
        return rows.fetchall()

    def _one(self, sku_id: str) -> sqlite3.Row:
        rows = self._positions("id", sku_id)
        if not rows:
            raise KeyError(f"unknown SKU {sku_id!r}")
        return rows[0]

    def _report(self, row: sqlite3.Row | dict[str, Any], as_of: str | None = None) -> dict[str, Any]:
        available = row["factory"] + row["storage"] - row["backlog"]
        return {
            "sku": row["sku"],
            "as_of": as_of or self.meta("as_of"),
            "factory_stock_units": round(row["factory"], 1),
            "storage_stock_units": round(row["storage"], 1),
            "open_backlog_units": round(row["backlog"], 1),
            "accepted_extra_orders_units": round(row["accepted"], 1),
            "available_units": round(available, 1),
            "avg_daily_demand_units": round(row["demand"], 2),
            "avg_daily_production_units": round(row["production"], 2),
            "days_of_cover": round(available / row["demand"], 1) if row["demand"] > 0 else None,
        }

    def position(self, sku_id: str, as_of: str | None = None) -> dict[str, Any]:
        """A product's position today, or as it stood at the end of a past day."""
        if as_of is None or as_of == self.meta("as_of"):
            return self._report(self._one(sku_id))
        if not self.meta("history_start") <= as_of <= self.meta("as_of"):
            raise ValueError(f"{as_of} is outside the recorded history")
        low = self.db.execute("SELECT factory_low, storage_low, backlog_low FROM balance WHERE sku = ?", (sku_id,))
        if (lows := low.fetchone()) is None:
            raise KeyError(f"unknown SKU {sku_id!r}")
        made, issued, delivered, ordered = history.totals_at(self.db, sku_id, as_of)
        accepted = self.db.execute(
            "SELECT COALESCE(SUM(payload ->> '$.qty'), 0) FROM event a "
            "WHERE kind = 'accept_order' AND payload ->> '$.sku' = ?1 AND model_date <= ?2 AND NOT EXISTS ("
            "    SELECT 1 FROM event c WHERE c.kind = 'close_order' AND c.payload ->> '$.order' = a.id "
            "    AND c.model_date <= ?2)",
            (sku_id, as_of),
        ).fetchone()[0]
        demand, production = self.db.execute(
            "SELECT AVG(sales_order), AVG(production) FROM flow WHERE sku = ?1 AND date IN ("
            "    SELECT date FROM day WHERE date <= ?2 ORDER BY date DESC LIMIT ?3)",
            (sku_id, as_of, WINDOW_DAYS),
        ).fetchone()
        row = {
            "sku": sku_id,
            "factory": made - issued - lows["factory_low"],
            "storage": issued - delivered - lows["storage_low"],
            "backlog": ordered - delivered - lows["backlog_low"] + accepted,
            "accepted": accepted,
            "demand": demand or 0.0,
            "production": production or 0.0,
        }
        return self._report(row, as_of)

    def positions(self) -> list[dict[str, Any]]:
        """Every product's position, with its group, lowest days of cover first."""
        return sorted(
            (self._report(row) | {"group": row["grp"]} for row in self._all()),
            key=lambda p: (p["days_of_cover"] is None, p["days_of_cover"] or 0),
        )

    def _group(self, group: str) -> tuple[list[sqlite3.Row], float, float, list[dict[str, Any]]]:
        rows = self._positions("grp", group)
        if not rows:
            raise KeyError(f"unknown group {group!r}")
        load = sum(r["production"] * (r["ton_per_unit"] or 0) for r in rows)
        capacity = self.assumption(f"group_capacity_tons_per_day:{group}") or 0.0
        downtime = [e["payload"] for e in self.events("downtime") if e["payload"]["group"] == group]
        return rows, capacity, load, downtime

    def group(self, group: str) -> dict[str, Any]:
        rows, capacity, load, downtime = self._group(group)
        positions = sorted(
            (self._report(r) for r in rows),
            key=lambda p: (p["days_of_cover"] is None, p["days_of_cover"] or 0),
        )
        return {
            "group": group,
            "capacity_tons_per_day": round(capacity, 2),
            "avg_load_tons_per_day": round(load, 2),
            "spare_tons_per_day": round(max(0.0, capacity - load), 2),
            "utilization": round(load / capacity, 3) if capacity else None,
            "scheduled_downtime": downtime,
            "skus_by_days_of_cover": [
                {k: p[k] for k in ("sku", "available_units", "avg_daily_demand_units", "days_of_cover")}
                for p in positions
            ],
        }

    def _plan(self, sku_id: str, horizon_days: int, extra_qty: float, due_in_days: int | None) -> Plan:
        due = due_in_days or horizon_days
        if horizon_days < 1:
            raise ValueError("horizon_days must be at least 1")
        if extra_qty < 0:
            raise ValueError("extra_qty cannot be negative")
        if not 1 <= due <= horizon_days:
            raise ValueError(f"due_in_days must be between 1 and horizon_days ({horizon_days})")

        row = self._one(sku_id)
        _, capacity, load, downtime = self._group(row["grp"])
        spare_units = max(0.0, capacity - load) / row["ton_per_unit"] if row["ton_per_unit"] else 0.0
        days = np.arange(1, horizon_days + 1)
        fraction = np.ones(horizon_days)
        for d in downtime:
            covered = (days >= d["from_day"]) & (days <= d["to_day"])
            fraction[covered] = np.minimum(fraction[covered], d["capacity_fraction"])

        # Spare capacity is used greedily on fully open days up to the due day.
        open_spare = np.where((days <= due) & (fraction == 1.0), spare_units, 0.0)
        extra_made = np.diff(np.minimum(np.cumsum(open_spare), extra_qty), prepend=0.0)
        return Plan(
            start=row["factory"] + row["storage"] - row["backlog"],
            production=row["production"],
            demand=row["demand"],
            fraction=fraction,
            extra_made=extra_made,
            spare_by_due=float(open_spare.sum()),
            extra_qty=extra_qty,
            due=due,
        )

    def project(
        self, sku_id: str, horizon_days: int, extra_qty: float = 0.0, due_in_days: int | None = None
    ) -> dict[str, Any]:
        """Day-by-day available units if the trailing average rates continue."""
        plan = self._plan(sku_id, horizon_days, extra_qty, due_in_days)
        trace = plan.run(plan.production, plan.demand)
        short = np.flatnonzero(trace < 0)
        result = {
            "sku": sku_id,
            "horizon_days": horizon_days,
            "starting_available_units": round(plan.start, 1),
            "ending_available_units": round(float(trace[-1]), 1),
            "first_shortfall_day": int(short[0]) + 1 if short.size else None,
            "daily_available_units": [round(float(net), 1) for net in trace],
        }
        if extra_qty:
            result |= {
                "extra_order_units": extra_qty,
                "extra_due_in_days": plan.due,
                "extra_units_from_spare_capacity": round(float(plan.extra_made.sum()), 1),
                "feasible_without_shortfall": not short.size,
                "max_feasible_extra_units": round(float(plan.limit(plan.production, plan.demand)), 1),
            }
        return result

    def simulate(
        self,
        sku_id: str,
        horizon_days: int,
        extra_qty: float = 0.0,
        due_in_days: int | None = None,
        paths: int = DEFAULT_PATHS,
        service_level: float = 0.95,
        seed: int = 0,
    ) -> dict[str, Any]:
        """The same projection under uncertainty.

        Each path draws whole days, production and demand together, from the trailing window,
        which keeps whatever correlation the two had. `project` answers "what if the average
        continues"; this answers "how often does it go wrong if recent days repeat at random".
        """
        plan = self._plan(sku_id, horizon_days, extra_qty, due_in_days)
        window = self.db.execute(
            "SELECT production, sales_order FROM flow WHERE sku = ? AND date >= ?", (sku_id, self._window_start())
        ).fetchall()
        made, ordered = np.array(window, dtype=float).T
        draws = np.random.default_rng(seed).integers(len(window), size=(paths, horizon_days))
        net = plan.run(made[draws], ordered[draws])
        lowest = net.min(axis=1)
        limits = plan.limit(made[draws], ordered[draws])
        p5, p50, p95 = np.percentile(net, [5, 50, 95], axis=0)
        return {
            "sku": sku_id,
            "horizon_days": horizon_days,
            "paths": paths,
            "extra_order_units": extra_qty,
            "extra_due_in_days": plan.due,
            "shortfall_probability": round(float((lowest < 0).mean()), 4),
            "lowest_available_units": {
                name: round(float(value), 1)
                for name, value in zip(("p5", "p50", "p95"), np.percentile(lowest, [5, 50, 95]), strict=True)
            },
            "daily_available_units": {
                "p5": [round(float(v), 1) for v in p5],
                "p50": [round(float(v), 1) for v in p50],
                "p95": [round(float(v), 1) for v in p95],
            },
            "service_level": service_level,
            "max_extra_units_at_service_level": round(float(np.quantile(limits, 1 - service_level)), 1),
        }

    def search(self, text: str, limit: int = 20) -> dict[str, list[dict[str, Any]]]:
        """Products, groups, materials and suppliers whose id or attributes contain `text`."""
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = (f"%{escaped}%",)
        match = "LIKE ?1 ESCAPE '\\'"
        lookups = {
            "products": f"SELECT id AS sku, grp AS 'group', subgroup FROM sku WHERE id {match} OR subgroup {match}",
            "groups": f"SELECT grp AS 'group', COUNT(*) AS products FROM sku WHERE grp {match} GROUP BY grp",
            "materials": f"SELECT id AS material, supplier FROM material WHERE id {match}",
            "suppliers": f"SELECT id AS supplier, spend_area FROM supplier WHERE id {match} OR spend_area {match}",
        }
        found = {
            kind: [dict(r) for r in self.db.execute(f"{sql} ORDER BY 1 LIMIT {int(limit)}", like)]
            for kind, sql in lookups.items()
        }
        return {kind: rows for kind, rows in found.items() if rows}

    def _uses(self, materials: list[str]) -> dict[str, tuple[float, list[str]]]:
        """Planned daily use of each material at recent production rates, and the products that use it."""
        found: dict[str, tuple[float, list[str]]] = {m: (0.0, []) for m in materials}
        marks = ", ".join("?" * len(materials))
        # Rates only for the products that use these materials, each read through the (sku, date) key.
        rows = self.db.execute(
            f"""
            WITH used AS (SELECT sku, material, qty FROM bom WHERE material IN ({marks})),
                 rates AS (SELECT f.sku, AVG(f.production) AS production
                           FROM (SELECT DISTINCT sku FROM used) u CROSS JOIN flow f ON f.sku = u.sku AND f.date >= ?
                           GROUP BY f.sku)
            SELECT used.material, used.sku, used.qty * rates.production
            FROM used JOIN rates ON rates.sku = used.sku ORDER BY used.material, used.sku
            """,
            (*materials, self._window_start()),
        )
        for material, sku, use in rows:
            total, products = found[material]
            found[material] = (total + use, [*products, sku])
        return found

    def _material(self, row: sqlite3.Row, use: float, products: list[str]) -> dict[str, Any]:
        today = date.fromisoformat(self.meta("as_of"))
        return {
            "material": row["id"],
            "supplier": row["supplier"],
            "on_hand_units": round(row["on_hand"], 1),
            "planned_daily_use_units": round(use, 2),
            "days_of_cover": round(row["on_hand"] / use, 1) if use > 0 else None,
            "lead_days": row["lead_days"],
            "unit_cost": row["unit_cost"],
            "stock_value": round(row["on_hand"] * row["unit_cost"], 2),
            "open_orders": [
                {
                    "order": o["reference"],
                    "units": o["qty"],
                    "promised": o["promised"],
                    "days_overdue": max(0, (today - date.fromisoformat(o["promised"])).days),
                }
                for o in upstream.open_orders(self.db, "material", row["id"])
            ],
            "used_by": products,
        }

    def material(self, material_id: str) -> dict[str, Any]:
        rows = upstream.stock(self.db, "WHERE m.id = ?", (material_id,))
        if not rows:
            raise KeyError(f"unknown material {material_id!r}")
        return self._material(rows[0], *self._uses([material_id])[material_id])

    def supplier(self, supplier_id: str) -> dict[str, Any]:
        """A supplier's delivery record and the materials it supplies, lowest cover first."""
        record = self.db.execute("SELECT * FROM supplier WHERE id = ?", (supplier_id,)).fetchone()
        if record is None:
            raise KeyError(f"unknown supplier {supplier_id!r}")
        rows = upstream.stock(self.db, "WHERE m.supplier = ?", (supplier_id,))
        uses = self._uses([row["id"] for row in rows])
        materials = [self._material(row, *uses[row["id"]]) for row in rows]
        materials.sort(key=lambda m: (m["days_of_cover"] is None, m["days_of_cover"] or 0))
        received, late = record["orders_received"], record["orders_late"]
        today = self.meta("as_of")
        placed = upstream.open_orders(self.db, "supplier", supplier_id)
        return {
            "supplier": supplier_id,
            "spend_area": record["spend_area"],
            "orders_received": received,
            "share_late": round(late / received, 3) if received else None,
            "avg_days_late_when_late": round(record["days_late"] / late, 1) if late else None,
            "open_orders": len(placed),
            "overdue_orders": sum(o["promised"] < today for o in placed),
            "materials": [
                {k: m[k] for k in ("material", "on_hand_units", "planned_daily_use_units", "days_of_cover", "used_by")}
                for m in materials
            ],
        }

    def _all(self) -> list[sqlite3.Row]:
        """Unrounded positions for every SKU, one group at a time."""
        groups = [g for (g,) in self.db.execute("SELECT DISTINCT grp FROM sku ORDER BY grp")]
        return [row for group in groups for row in self._positions("grp", group)]

    def supplier_delay(self, supplier_id: str, delay_days: int, horizon_days: int = 60) -> dict[str, Any]:
        """What changes if everything this supplier delivers arrives `delay_days` later than planned.

        Both runs follow `upstream.outlook`; only materials and products whose outcome differs
        from the run without the delay are listed.
        """
        if delay_days < 0 or horizon_days < 1:
            raise ValueError("delay_days cannot be negative and horizon_days must be at least 1")
        if not self.db.execute("SELECT 1 FROM supplier WHERE id = ?", (supplier_id,)).fetchone():
            raise KeyError(f"unknown supplier {supplier_id!r}")
        theirs = [
            m
            for (m,) in self.db.execute(
                "SELECT id FROM material WHERE supplier = ?1 UNION "
                "SELECT material FROM purchase_order WHERE supplier = ?1 AND received IS NULL ORDER BY 1",
                (supplier_id,),
            )
        ]
        positions = [dict(row) for row in self._all()]
        today = date.fromisoformat(self.meta("as_of")).toordinal()
        before = upstream.outlook(self.db, positions, today, horizon_days)
        after = upstream.outlook(self.db, positions, today, horizon_days, supplier_id, delay_days)
        empty_before, empty_after = before.first_empty(), after.first_empty()
        short_before, short_after = before.first_short(), after.first_short()
        lost = dict(zip(after.products, (after.lost_output - before.lost_output).tolist(), strict=True))
        return {
            "supplier": supplier_id,
            "delay_days": delay_days,
            "horizon_days": horizon_days,
            "materials_running_out": [
                {"material": m, "runs_out_day": empty_after[m], "without_delay": empty_before[m]}
                for m in theirs
                if empty_after[m] != empty_before[m]
            ],
            "products_affected": sorted(
                (
                    {
                        "sku": sku,
                        "output_lost_units": round(units, 1),
                        "first_shortfall_day": short_after[sku],
                        "without_delay": short_before[sku],
                    }
                    for sku, units in lost.items()
                    if units > 1e-9
                ),
                key=lambda p: (p["first_shortfall_day"] is None, p["first_shortfall_day"] or 0, p["sku"]),
            ),
        }

    def capital(self) -> dict[str, Any]:
        """Money tied up in stock and committed to open purchase orders, at cost."""
        materials = upstream.stock(self.db)
        cost = {m["id"]: m["unit_cost"] for m in materials}
        unit_value = dict(self.db.execute("SELECT sku, conversion FROM product_cost"))
        for sku, material, qty in self.db.execute("SELECT sku, material, qty FROM bom"):
            unit_value[sku] = unit_value.get(sku, 0.0) + qty * cost[material]
        finished = sum((p["factory"] + p["storage"]) * unit_value.get(p["sku"], 0.0) for p in self._all())
        return {
            "as_of": self.meta("as_of"),
            "materials_on_hand": round(sum(m["on_hand"] * m["unit_cost"] for m in materials), 2),
            "finished_goods": round(finished, 2),
            "open_purchase_orders": round(
                sum(o["qty"] * cost[o["material"]] for o in upstream.open_orders(self.db)), 2
            ),
        }

    def history(self, kind: str, id: str = "", months: int = 12) -> dict[str, Any]:
        """Month-by-month record of a product, material, supplier or the whole company, oldest first.

        Each also lists the facts about it that have changed and, where materials are involved,
        the spells when one was effectively out (less than a day's use on hand).
        """
        if kind not in history.REPORTS:
            raise ValueError(f"kind must be one of {tuple(history.REPORTS)}")
        rows = self.db.execute(history.REPORTS[kind], {"id": id, "months": months}).fetchall()
        if not rows:
            raise KeyError(f"no history for {kind} {id!r}")
        out: dict[str, Any] = {"kind": kind, "months": [_rounded(dict(r)) for r in reversed(rows)]}
        if kind != "company":
            out[kind] = id
            out["changes"] = self._changes(history.CHANGES_TO[kind], {"id": id})
        first = out["months"][0]["month"] + "-01"
        scope = {"material": "material = ?", "supplier": "supplier = ?"}.get(kind)
        if kind != "product":
            args = (first, id) if scope else (first,)
            out["shortages"] = history.spells(self.db, f"last >= ? AND {scope or 'TRUE'}", args)
        return out

    def _changes(self, where: str, args: dict[str, str]) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT kind, id, field, value AS was, valid_from AS 'from', valid_to AS until, recorded_at AS learned "
            f"FROM superseded WHERE {where} ORDER BY valid_to, id, field",
            args,
        )
        return [dict(r) for r in rows]

    def changes(self, since: str) -> dict[str, Any]:
        """Everything that stopped being true, and every update and decision, on or after `since`."""
        events = self.db.execute("SELECT * FROM event WHERE model_date >= ? ORDER BY id", (since,))
        return {
            "since": since,
            "facts": self._changes("valid_to >= :since", {"since": since}),
            "events": [dict(r) | {"payload": json.loads(r["payload"])} for r in events],
        }

    def allocation(self, month: str | None = None) -> dict[str, Any]:
        """Where money sat at the end of a month: by supplier for materials and open orders, by group for goods."""
        month = month or self.db.execute("SELECT MAX(id) FROM period").fetchone()[0]
        if not self.db.execute("SELECT 1 FROM period WHERE id = ?", (month,)).fetchone():
            raise KeyError(f"no recorded month {month!r}")
        suppliers = self.db.execute(history.ALLOCATION_BY_SUPPLIER, (month,)).fetchall()
        groups = self.db.execute(history.ALLOCATION_BY_GROUP, (month,)).fetchall()
        return {
            "month": month,
            "by_supplier": [_rounded(dict(r)) for r in suppliers],
            "finished_goods_by_group": [_rounded(dict(r)) for r in groups],
        }

    def place_order(self, reference: str, material_id: str, qty: float, promised: str) -> None:
        upstream.place_order(self.db, PurchaseOrder(reference, material_id, self.meta("as_of"), promised, qty))

    def receive(self, reference: str, date: str | None = None) -> None:
        upstream.receive(self.db, reference, date or self.meta("as_of"))

    def record(self, kind: str, payload: dict[str, Any], actor: str, note: str = "") -> dict[str, Any]:
        if kind not in EVENT_KINDS:
            raise ValueError(f"kind must be one of {EVENT_KINDS}")
        if kind == "accept_order":
            self._one(payload["sku"])
            payload = {
                "sku": payload["sku"],
                "qty": float(payload["qty"]),
                "due_in_days": int(payload.get("due_in_days", 0)),
            }
        if kind == "close_order":
            if payload["outcome"] not in ORDER_OUTCOMES:
                raise ValueError(f"outcome must be one of {ORDER_OUTCOMES}")
            payload = {"order": int(payload["order"]), "outcome": payload["outcome"]}
            state = self.db.execute(
                "SELECT kind, EXISTS (SELECT 1 FROM event c WHERE c.kind = 'close_order' "
                "AND c.payload ->> '$.order' = e.id) FROM event e WHERE id = ?",
                (payload["order"],),
            ).fetchone()
            if state is None or state[0] != "accept_order":
                raise KeyError(f"event {payload['order']} is not an accepted order")
            if state[1]:
                raise ValueError(f"order {payload['order']} is already closed")
        if kind == "downtime":
            payload = {
                "group": payload["group"],
                "from_day": int(payload["from_day"]),
                "to_day": int(payload["to_day"]),
                "capacity_fraction": float(payload.get("capacity_fraction", 0.0)),
            }
        with transaction(self.db):
            cursor = self.db.execute(
                "INSERT INTO event (recorded_at, actor, kind, payload, note, model_date) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    actor,
                    kind,
                    json.dumps(payload),
                    note,
                    self.meta("as_of"),
                ),
            )
        return {"event_id": cursor.lastrowid, "kind": kind, "payload": payload}

    def overview(self) -> dict[str, Any]:
        groups: dict[str, list[str]] = {}
        for s in self.skus():
            groups.setdefault(s["grp"], []).append(s["id"])
        return {
            "as_of": self.meta("as_of"),
            "history_start": self.meta("history_start"),
            "source": self.meta("source"),
            "groups": groups,
            "data_issues": [r[0] for r in self.db.execute("SELECT text FROM data_issue")],
            "modelling_notes": [
                "stock/backlog derived from production, factory issue, delivery and sales-order flows",
                f"rates are trailing {WINDOW_DAYS}-day averages",
                "opening balances and group capacities are inferred; see assumptions",
            ],
            "recent_events": self.events(limit=10),
        }


def _rounded(row: dict[str, Any]) -> dict[str, Any]:
    return {key: round(value, 2) if isinstance(value, float) else value for key, value in row.items()}
