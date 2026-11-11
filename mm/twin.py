"""The manufacturer model: positions, group capacity, projections and a shared decision log.

Every figure is defined in `mm/handbook.py`. Reads come from the running balances kept by
`mm.store`, so their cost does not depend on the length of the history.
"""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from mm import store
from mm.ingest_supplygraph import Flow
from mm.store import WINDOW_DAYS

EVENT_KINDS = ("accept_order", "production_change", "downtime", "note")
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
    FROM event WHERE kind = 'accept_order' GROUP BY 1
) a ON a.sku = s.id
WHERE s.{column} = :value
ORDER BY s.id
"""


class Twin:
    def __init__(self, path: Path | str):
        self.db = sqlite3.connect(path)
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

    def _report(self, row: sqlite3.Row) -> dict[str, Any]:
        available = row["factory"] + row["storage"] - row["backlog"]
        return {
            "sku": row["sku"],
            "as_of": self.meta("as_of"),
            "factory_stock_units": round(row["factory"], 1),
            "storage_stock_units": round(row["storage"], 1),
            "open_backlog_units": round(row["backlog"], 1),
            "accepted_extra_orders_units": round(row["accepted"], 1),
            "available_units": round(available, 1),
            "avg_daily_demand_units": round(row["demand"], 2),
            "avg_daily_production_units": round(row["production"], 2),
            "days_of_cover": round(available / row["demand"], 1) if row["demand"] > 0 else None,
        }

    def position(self, sku_id: str) -> dict[str, Any]:
        return self._report(self._one(sku_id))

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

    def _plan(self, sku_id: str, horizon_days: int, extra_qty: float, due_in_days: int | None) -> "Plan":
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
        if kind == "downtime":
            payload = {
                "group": payload["group"],
                "from_day": int(payload["from_day"]),
                "to_day": int(payload["to_day"]),
                "capacity_fraction": float(payload.get("capacity_fraction", 0.0)),
            }
        cursor = self.db.execute(
            "INSERT INTO event (recorded_at, actor, kind, payload, note) VALUES (?, ?, ?, ?, ?)",
            (datetime.now(UTC).isoformat(timespec="seconds"), actor, kind, json.dumps(payload), note),
        )
        self.db.commit()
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


@dataclass(frozen=True)
class Plan:
    """One SKU's projection, with everything fixed except daily production and demand.

    `run` and `limit` take either scalars (the average rates) or arrays of shape
    (paths, horizon), so the deterministic projection and the simulation share one definition.
    """

    start: float
    production: float
    demand: float
    fraction: np.ndarray
    extra_made: np.ndarray
    spare_by_due: float
    extra_qty: float
    due: int

    def _baseline(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        return self.start + np.cumsum(production * self.fraction - demand, axis=-1)

    def run(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        """Available units at the end of each day, with the extra order shipped on its due day."""
        shipped = np.where(np.arange(1, len(self.fraction) + 1) >= self.due, self.extra_qty, 0.0)
        return self._baseline(production, demand) + np.cumsum(self.extra_made) - shipped

    def limit(self, production: float | np.ndarray, demand: float | np.ndarray) -> np.ndarray:
        """The largest extra order that stays out of shortage; zero if there is one already."""
        baseline = self._baseline(production, demand)
        headroom = baseline[..., self.due - 1 :].min(axis=-1) + self.spare_by_due
        return np.where(baseline.min(axis=-1) >= 0, np.maximum(headroom, 0.0), 0.0)
