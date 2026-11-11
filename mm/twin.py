import json
import sqlite3
from datetime import UTC, datetime

WINDOW_DAYS = 28
CAPACITY_PERCENTILE = 0.95
EVENT_KINDS = ("accept_order", "production_change", "downtime", "note")
OPENING_BASIS = "smallest opening balance that keeps the running balance non-negative over the history"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sku (id TEXT PRIMARY KEY, source_column TEXT, grp TEXT, subgroup TEXT, ton_per_unit REAL);
CREATE TABLE location (sku TEXT, plant TEXT, storage TEXT);
CREATE TABLE flow (sku TEXT, date TEXT, production REAL, factory_issue REAL, delivery REAL, sales_order REAL,
                   PRIMARY KEY (sku, date));
CREATE TABLE assumption (key TEXT PRIMARY KEY, value REAL, basis TEXT);
CREATE TABLE data_issue (text TEXT);
CREATE TABLE event (id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT, actor TEXT, kind TEXT,
                    payload TEXT, note TEXT);
"""


def build(canonical, path):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO sku VALUES (:id, :source_column, :group, :subgroup, :ton_per_unit)", canonical.skus)
    db.executemany("INSERT INTO location VALUES (:sku, :plant, :storage)", canonical.locations)
    db.executemany(
        "INSERT INTO flow VALUES (:sku, :date, :production, :factory_issue, :delivery, :sales_order)", canonical.flows
    )
    db.executemany("INSERT INTO data_issue VALUES (?)", [(issue,) for issue in canonical.data_issues])
    dates = sorted({f["date"] for f in canonical.flows})
    db.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [
            ("as_of", dates[-1]),
            ("history_start", dates[0]),
            ("source", "SupplyGraph (Wasi et al. 2024), FMCG manufacturer, Bangladesh"),
        ],
    )
    infer_opening_balances(db)
    infer_group_capacity(db)
    db.commit()
    return db


def infer_opening_balances(db):
    for (sku,) in db.execute("SELECT id FROM sku").fetchall():
        factory = storage = backlog = 0.0
        low_factory = low_storage = low_backlog = 0.0
        for made, issued, delivered, ordered in db.execute(
            "SELECT production, factory_issue, delivery, sales_order FROM flow WHERE sku=? ORDER BY date", (sku,)
        ):
            factory += made - issued
            storage += issued - delivered
            backlog += ordered - delivered
            low_factory, low_storage, low_backlog = (
                min(low_factory, factory),
                min(low_storage, storage),
                min(low_backlog, backlog),
            )
        db.executemany(
            "INSERT INTO assumption VALUES (?, ?, ?)",
            [
                (f"opening_factory_stock:{sku}", -low_factory, OPENING_BASIS),
                (f"opening_storage_stock:{sku}", -low_storage, OPENING_BASIS),
                (f"opening_backlog:{sku}", -low_backlog, OPENING_BASIS),
            ],
        )


def infer_group_capacity(db):
    daily = {}
    for group, _, tons in db.execute(
        "SELECT s.grp, f.date, SUM(f.production * COALESCE(s.ton_per_unit, 0)) "
        "FROM flow f JOIN sku s ON s.id = f.sku GROUP BY s.grp, f.date ORDER BY f.date"
    ):
        daily.setdefault(group, []).append(tons)
    for group, series in daily.items():
        weekly = sorted(sum(series[i : i + 7]) / 7 for i in range(len(series) - 6))
        capacity = weekly[min(len(weekly) - 1, int(CAPACITY_PERCENTILE * len(weekly)))]
        basis = (
            f"{int(CAPACITY_PERCENTILE * 100)}th percentile of rolling 7-day average group output; "
            "true capacity not in source data"
        )
        db.execute("INSERT INTO assumption VALUES (?, ?, ?)", (f"group_capacity_tons_per_day:{group}", capacity, basis))


class Twin:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row

    def meta(self, key):
        return self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]

    def assumption(self, key):
        row = self.db.execute("SELECT value FROM assumption WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def skus(self, group=None):
        where, args = ("WHERE grp=?", (group,)) if group else ("", ())
        return [dict(r) for r in self.db.execute(f"SELECT * FROM sku {where} ORDER BY id", args)]

    def sku(self, sku_id):
        row = self.db.execute("SELECT * FROM sku WHERE id=?", (sku_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown SKU {sku_id!r}")
        return dict(row)

    def events(self, kind=None, limit=None):
        where, args = ("WHERE kind=?", (kind,)) if kind else ("", ())
        rows = [
            dict(r) | {"payload": json.loads(r["payload"])}
            for r in self.db.execute(f"SELECT * FROM event {where} ORDER BY id", args)
        ]
        return rows[-limit:] if limit else rows

    def accepted_qty(self, sku_id):
        return sum(e["payload"]["qty"] for e in self.events("accept_order") if e["payload"]["sku"] == sku_id)

    def rates(self, sku_id):
        rows = self.db.execute(
            "SELECT sales_order, production FROM flow WHERE sku=? ORDER BY date DESC LIMIT ?", (sku_id, WINDOW_DAYS)
        ).fetchall()
        return sum(r[0] for r in rows) / len(rows), sum(r[1] for r in rows) / len(rows)

    def position(self, sku_id):
        self.sku(sku_id)
        made, issued, delivered, ordered = self.db.execute(
            "SELECT SUM(production), SUM(factory_issue), SUM(delivery), SUM(sales_order) FROM flow WHERE sku=?",
            (sku_id,),
        ).fetchone()
        accepted = self.accepted_qty(sku_id)
        factory = self.assumption(f"opening_factory_stock:{sku_id}") + made - issued
        storage = self.assumption(f"opening_storage_stock:{sku_id}") + issued - delivered
        backlog = self.assumption(f"opening_backlog:{sku_id}") + ordered - delivered + accepted
        demand, production = self.rates(sku_id)
        available = factory + storage - backlog
        return {
            "sku": sku_id,
            "as_of": self.meta("as_of"),
            "factory_stock_units": round(factory, 1),
            "storage_stock_units": round(storage, 1),
            "open_backlog_units": round(backlog, 1),
            "accepted_extra_orders_units": round(accepted, 1),
            "available_units": round(available, 1),
            "avg_daily_demand_units": round(demand, 2),
            "avg_daily_production_units": round(production, 2),
            "days_of_cover": round(available / demand, 1) if demand > 0 else None,
        }

    def group(self, group):
        skus = self.skus(group)
        if not skus:
            raise KeyError(f"unknown group {group!r}")
        load = sum(self.rates(s["id"])[1] * (s["ton_per_unit"] or 0) for s in skus)
        capacity = self.assumption(f"group_capacity_tons_per_day:{group}")
        downtime = [e["payload"] for e in self.events("downtime") if e["payload"]["group"] == group]
        positions = sorted(
            (self.position(s["id"]) for s in skus),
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

    def project(self, sku_id, horizon_days, extra_qty=0.0, due_in_days=None):
        due = due_in_days or horizon_days
        if horizon_days < 1:
            raise ValueError("horizon_days must be at least 1")
        if extra_qty < 0:
            raise ValueError("extra_qty cannot be negative")
        if not 1 <= due <= horizon_days:
            raise ValueError(f"due_in_days must be between 1 and horizon_days ({horizon_days})")

        sku = self.sku(sku_id)
        position = self.position(sku_id)
        group = self.group(sku["grp"])
        spare_units = group["spare_tons_per_day"] / sku["ton_per_unit"] if sku["ton_per_unit"] else 0.0
        days = range(1, horizon_days + 1)
        fraction = {
            day: min(
                [
                    1.0,
                    *(
                        d["capacity_fraction"]
                        for d in group["scheduled_downtime"]
                        if d["from_day"] <= day <= d["to_day"]
                    ),
                ]
            )
            for day in days
        }

        def run(qty):
            net, made, trace = position["available_units"], 0.0, []
            for day in days:
                net += position["avg_daily_production_units"] * fraction[day] - position["avg_daily_demand_units"]
                if day <= due and fraction[day] == 1.0:
                    step = min(spare_units, qty - made)
                    made += step
                    net += step
                if day == due:
                    net -= qty
                trace.append(net)
            return trace, made

        trace, extra_made = run(extra_qty)
        first_shortfall = next((day for day, net in zip(days, trace, strict=True) if net < 0), None)
        result = {
            "sku": sku_id,
            "horizon_days": horizon_days,
            "starting_available_units": position["available_units"],
            "ending_available_units": round(trace[-1], 1),
            "first_shortfall_day": first_shortfall,
            "daily_available_units": [round(net, 1) for net in trace],
        }
        if extra_qty:
            baseline, _ = run(0.0)
            spare_by_due = spare_units * sum(1 for day in days if day <= due and fraction[day] == 1.0)
            headroom = min(baseline[due - 1 :]) + spare_by_due if min(baseline) >= 0 else 0.0
            result |= {
                "extra_order_units": extra_qty,
                "extra_due_in_days": due,
                "extra_units_from_spare_capacity": round(extra_made, 1),
                "feasible_without_shortfall": first_shortfall is None,
                "max_feasible_extra_units": round(max(0.0, headroom), 1),
            }
        return result

    def record(self, kind, payload, actor, note=""):
        if kind not in EVENT_KINDS:
            raise ValueError(f"kind must be one of {EVENT_KINDS}")
        if kind == "accept_order":
            self.sku(payload["sku"])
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

    def overview(self):
        groups = {}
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
