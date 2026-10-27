"""The manufacturer model: a persistent, shared state of the company.

State lives in a SQLite file so it outlives any LLM session or user. Facts come
from source data; anything inferred is stored in `assumption` with its basis;
decisions made later are appended to `event` and change what everyone sees.
"""
import json
import sqlite3
from datetime import datetime, timezone

WINDOW_DAYS = 28
CAPACITY_PERCENTILE = 0.95
EVENT_KINDS = ("accept_order", "production_change", "downtime", "note")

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
    db.executemany("INSERT INTO data_issue VALUES (?)", [(t,) for t in canonical.data_issues])
    dates = sorted({f["date"] for f in canonical.flows})
    db.execute("INSERT INTO meta VALUES ('as_of', ?)", (dates[-1],))
    db.execute("INSERT INTO meta VALUES ('history_start', ?)", (dates[0],))
    db.execute("INSERT INTO meta VALUES ('source', 'SupplyGraph (Wasi et al. 2024), FMCG manufacturer, Bangladesh')")
    _infer_assumptions(db)
    db.commit()
    return db


def _infer_assumptions(db):
    for (sku,) in db.execute("SELECT id FROM sku").fetchall():
        f = s = b = 0.0
        min_f = min_s = min_b = 0.0
        for p, i, d, o in db.execute(
            "SELECT production, factory_issue, delivery, sales_order FROM flow WHERE sku=? ORDER BY date", (sku,)
        ):
            f += p - i
            s += i - d
            b += o - d
            min_f, min_s, min_b = min(min_f, f), min(min_s, s), min(min_b, b)
        basis = "smallest opening balance that keeps the running balance non-negative over the history"
        db.execute("INSERT INTO assumption VALUES (?,?,?)", (f"opening_factory_stock:{sku}", -min_f, basis))
        db.execute("INSERT INTO assumption VALUES (?,?,?)", (f"opening_storage_stock:{sku}", -min_s, basis))
        db.execute("INSERT INTO assumption VALUES (?,?,?)", (f"opening_backlog:{sku}", -min_b, basis))

    daily = {}
    for grp, date, tons in db.execute(
        "SELECT s.grp, f.date, SUM(f.production * COALESCE(s.ton_per_unit, 0)) "
        "FROM flow f JOIN sku s ON s.id = f.sku GROUP BY s.grp, f.date ORDER BY f.date"
    ):
        daily.setdefault(grp, []).append(tons)
    for grp, series in daily.items():
        # weekly windows so non-production days count the same way they do in the load average
        weekly = sorted(sum(series[i:i + 7]) / 7 for i in range(len(series) - 6))
        cap = weekly[min(len(weekly) - 1, int(CAPACITY_PERCENTILE * len(weekly)))]
        db.execute(
            "INSERT INTO assumption VALUES (?,?,?)",
            (f"group_capacity_tons_per_day:{grp}", cap,
             f"{int(CAPACITY_PERCENTILE * 100)}th percentile of rolling 7-day average group output; "
             "true capacity not in source data"),
        )


class Twin:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row

    # ---------- reads ----------
    def meta(self, key):
        return self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()[0]

    def assumption(self, key):
        row = self.db.execute("SELECT value FROM assumption WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def skus(self, group=None):
        q, args = "SELECT * FROM sku", ()
        if group:
            q, args = q + " WHERE grp=?", (group,)
        return [dict(r) for r in self.db.execute(q + " ORDER BY id", args)]

    def sku(self, sku_id):
        row = self.db.execute("SELECT * FROM sku WHERE id=?", (sku_id,)).fetchone()
        if not row:
            raise KeyError(f"unknown SKU {sku_id!r}")
        return dict(row)

    def events(self, kind=None, limit=None):
        q, args = "SELECT * FROM event", []
        if kind:
            q += " WHERE kind=?"
            args.append(kind)
        q += " ORDER BY id"
        rows = [dict(r) | {"payload": json.loads(r["payload"])} for r in self.db.execute(q, args)]
        return rows[-limit:] if limit else rows

    def accepted_qty(self, sku_id):
        return sum(e["payload"]["qty"] for e in self.events("accept_order") if e["payload"]["sku"] == sku_id)

    def position(self, sku_id):
        """Stock and backlog as of the model's current date, including accepted orders."""
        self.sku(sku_id)
        p, i, d, o = self.db.execute(
            "SELECT SUM(production), SUM(factory_issue), SUM(delivery), SUM(sales_order) FROM flow WHERE sku=?",
            (sku_id,),
        ).fetchone()
        factory = self.assumption(f"opening_factory_stock:{sku_id}") + p - i
        storage = self.assumption(f"opening_storage_stock:{sku_id}") + i - d
        backlog = self.assumption(f"opening_backlog:{sku_id}") + o - d + self.accepted_qty(sku_id)
        demand, production = self._rates(sku_id)
        available = factory + storage - backlog
        return {
            "sku": sku_id,
            "as_of": self.meta("as_of"),
            "factory_stock_units": round(factory, 1),
            "storage_stock_units": round(storage, 1),
            "open_backlog_units": round(backlog, 1),
            "accepted_extra_orders_units": round(self.accepted_qty(sku_id), 1),
            "available_units": round(available, 1),
            "avg_daily_demand_units": round(demand, 2),
            "avg_daily_production_units": round(production, 2),
            "days_of_cover": round(available / demand, 1) if demand > 0 else None,
        }

    def _rates(self, sku_id):
        rows = self.db.execute(
            "SELECT sales_order, production FROM flow WHERE sku=? ORDER BY date DESC LIMIT ?", (sku_id, WINDOW_DAYS)
        ).fetchall()
        return sum(r[0] for r in rows) / len(rows), sum(r[1] for r in rows) / len(rows)

    def group(self, grp):
        skus = self.skus(grp)
        if not skus:
            raise KeyError(f"unknown group {grp!r}")
        load = sum(self._rates(s["id"])[1] * (s["ton_per_unit"] or 0) for s in skus)
        cap = self.assumption(f"group_capacity_tons_per_day:{grp}")
        downtime = [e for e in self.events("downtime") if e["payload"]["group"] == grp]
        positions = sorted(
            (self.position(s["id"]) for s in skus),
            key=lambda pos: (pos["days_of_cover"] is None, pos["days_of_cover"] if pos["days_of_cover"] is not None else 0),
        )
        return {
            "group": grp,
            "capacity_tons_per_day": round(cap, 2),
            "avg_load_tons_per_day": round(load, 2),
            "spare_tons_per_day": round(max(0.0, cap - load), 2),
            "utilization": round(load / cap, 3) if cap else None,
            "scheduled_downtime": [e["payload"] for e in downtime],
            "skus_by_days_of_cover": [
                {k: p[k] for k in ("sku", "available_units", "avg_daily_demand_units", "days_of_cover")} for p in positions
            ],
        }

    # ---------- what-if ----------
    def project(self, sku_id, horizon_days, extra_qty=0.0, due_in_days=None):
        """Project one SKU forward day by day.

        Baseline production and demand continue at their trailing averages. An extra
        order of `extra_qty` due on `due_in_days` may be covered by the group's spare
        capacity (spare tons/day turned into units of this SKU). Downtime events scale
        the group's baseline production and remove spare capacity on those days.
        """
        sku = self.sku(sku_id)
        pos = self.position(sku_id)
        grp = self.group(sku["grp"])
        due = due_in_days or horizon_days
        spare_units = grp["spare_tons_per_day"] / sku["ton_per_unit"] if sku["ton_per_unit"] else 0.0
        downtime = grp["scheduled_downtime"]

        net = pos["available_units"]
        extra_made = 0.0
        first_shortfall = None
        trace = []
        for day in range(1, horizon_days + 1):
            factor = 1.0
            for dt in downtime:
                if dt["from_day"] <= day <= dt["to_day"]:
                    factor = min(factor, dt["capacity_fraction"])
            net += pos["avg_daily_production_units"] * factor - pos["avg_daily_demand_units"]
            if extra_qty and day <= due and factor == 1.0:
                make = min(spare_units, extra_qty - extra_made)
                extra_made += make
                net += make
            if extra_qty and day == due:
                net -= extra_qty
            if net < 0 and first_shortfall is None:
                first_shortfall = day
            trace.append(round(net, 1))

        result = {
            "sku": sku_id,
            "horizon_days": horizon_days,
            "starting_available_units": pos["available_units"],
            "ending_available_units": trace[-1],
            "first_shortfall_day": first_shortfall,
            "daily_available_units": trace,
        }
        if extra_qty:
            ok_days = sum(1 for d in range(1, due + 1) if all(not (dt["from_day"] <= d <= dt["to_day"]) for dt in downtime))
            base_at_due = trace[due - 1] + extra_qty - extra_made
            result.update({
                "extra_order_units": extra_qty,
                "extra_due_in_days": due,
                "extra_units_from_spare_capacity": round(extra_made, 1),
                "feasible_without_shortfall": first_shortfall is None,
                "max_feasible_extra_units": round(max(0.0, base_at_due + spare_units * ok_days), 1),
            })
        return result

    # ---------- writes ----------
    def record(self, kind, payload, actor, note=""):
        if kind not in EVENT_KINDS:
            raise ValueError(f"kind must be one of {EVENT_KINDS}")
        if kind == "accept_order":
            self.sku(payload["sku"])
            payload = {"sku": payload["sku"], "qty": float(payload["qty"]), "due_in_days": int(payload.get("due_in_days", 0))}
        if kind == "downtime":
            payload = {"group": payload["group"], "from_day": int(payload["from_day"]), "to_day": int(payload["to_day"]),
                       "capacity_fraction": float(payload.get("capacity_fraction", 0.0))}
        cur = self.db.execute(
            "INSERT INTO event (recorded_at, actor, kind, payload, note) VALUES (?,?,?,?,?)",
            (datetime.now(timezone.utc).isoformat(timespec="seconds"), actor, kind, json.dumps(payload), note),
        )
        self.db.commit()
        return {"event_id": cur.lastrowid, "kind": kind, "payload": payload}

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
