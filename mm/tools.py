"""Tool surfaces over the twin: the three arms of the eval, and the full set served to clients."""

import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mm.database import connect
from mm.twin import Twin

Args = dict[str, Any]
MAX_ROWS = 300
MAX_RESULT_CHARS = 60_000
QUERY_SECONDS = 10


def _tool(name: str, description: str, props: dict[str, Args]) -> Args:
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"name": name, "description": description, "strict": True, "input_schema": schema}


STR = {"type": "string"}
NUM = {"type": "number"}
INT = {"type": "integer"}

TWIN_TOOLS = [
    _tool(
        "get_overview",
        "Model summary: current date, product groups and their SKUs, data issues, recent logged decisions.",
        {},
    ),
    _tool(
        "get_product",
        "Current position of one SKU: factory/storage stock, open backlog (including accepted extra orders), "
        "available units, 28-day demand and production rates, days of cover.",
        {"sku": STR},
    ),
    _tool(
        "get_group",
        "A product group's inferred capacity, load, spare capacity, scheduled downtime, and its SKUs ranked "
        "by days of cover (lowest first).",
        {"group": STR},
    ),
    _tool(
        "project",
        "Project one SKU forward day by day under the company's rules, optionally with an extra order. "
        "Use extra_units=0 for a plain projection. Returns feasibility and the first shortfall day.",
        {"sku": STR, "extra_units": NUM, "due_in_days": INT, "horizon_days": INT},
    ),
    _tool(
        "record_accepted_order",
        "Log an extra order the team has accepted. It is added to the SKU's backlog for everyone.",
        {"sku": STR, "qty": NUM, "due_in_days": INT, "note": STR},
    ),
    _tool(
        "record_downtime",
        "Log planned downtime for a product group. capacity_fraction is the share of normal output "
        "available on those days (0 = fully down).",
        {"group": STR, "from_day": INT, "to_day": INT, "capacity_fraction": NUM, "note": STR},
    ),
    _tool("record_note", "Log free-text context for the team.", {"text": STR}),
    _tool("list_events", "Decisions logged in the model, oldest first.", {"limit": INT}),
]

# Beyond the eight tools the archived eval used: lookup by partial name, the simulation, the
# past, and read-only SQL for whatever the tools above do not cover.
EXTRA_TOOLS = [
    _tool(
        "search",
        "Find products, product groups, materials and suppliers whose name contains the text. Use it to turn "
        "a partial or approximate name into the exact id the other tools need.",
        {"text": STR},
    ),
    _tool(
        "simulate",
        "The projection under uncertainty: recent days are replayed at random over many paths. Returns the "
        "chance of a shortfall and the largest extra order that stays in stock at the given service level.",
        {"sku": STR, "extra_units": NUM, "due_in_days": INT, "horizon_days": INT, "service_level": NUM},
    ),
    _tool(
        "get_product_on",
        "One SKU's position as it stood at the end of a past day (YYYY-MM-DD), in the same form as get_product.",
        {"sku": STR, "date": STR},
    ),
    _tool(
        "get_history",
        "Month-by-month record, oldest first, of a product, material, supplier or the whole company "
        "(kind='company', id=''). Includes the facts about it that changed and when, and material shortages.",
        {"kind": {"type": "string", "enum": ["product", "material", "supplier", "company"]}, "id": STR, "months": INT},
    ),
    _tool(
        "get_allocation",
        "Where money sat at the end of a month (YYYY-MM, or '' for the latest): materials on hand and open "
        "purchase orders by supplier, finished goods by product group.",
        {"month": STR},
    ),
    _tool(
        "get_changes",
        "What changed on or after a date (YYYY-MM-DD): facts that stopped being true, with the value they "
        "had and the days it held, plus data updates and logged decisions.",
        {"since": STR},
    ),
    _tool(
        "close_accepted_order",
        "Close an accepted extra order so it stops counting in the backlog. outcome is 'booked' once the "
        "order appears in the company's own sales orders, or 'cancelled'. order is the event id from list_events.",
        {"order": INT, "outcome": {"type": "string", "enum": ["booked", "cancelled"]}, "note": STR},
    ),
    _tool(
        "run_sql",
        "Run a read-only SQLite query on the model's own tables, for questions no other tool answers. "
        "Start with: SELECT name, sql FROM sqlite_master. Returns at most 300 rows.",
        {"query": STR},
    ),
]

SUPPLY_TOOLS = [
    _tool(
        "get_material",
        "A bought material: stock on hand, planned daily use, days of cover, lead time, cost, open purchase "
        "orders, and the products that use it.",
        {"material": STR},
    ),
    _tool(
        "get_supplier",
        "A supplier's delivery record (share of orders late, average days late), open and overdue orders, "
        "and its materials ranked by days of cover (lowest first).",
        {"supplier": STR},
    ),
    _tool(
        "supplier_delay",
        "What happens if everything a supplier delivers arrives delay_days late: which of its materials run "
        "out and when, how much output each product loses, and the first day each product falls short.",
        {"supplier": STR, "delay_days": INT, "horizon_days": INT},
    ),
    _tool(
        "get_capital",
        "Money tied up at cost: materials on hand, finished goods, and open purchase orders.",
        {},
    ),
]

RAW_TOOLS = [
    _tool("list_tables", "List tables in the company database with row counts.", {}),
    _tool("describe_table", "Columns and the first 3 rows of a table.", {"table": STR}),
    _tool(
        "run_sql",
        "Run a read-only SQLite query. Values are stored as text; CAST to REAL for math. Column names with "
        "special characters must be double-quoted. Returns at most 300 rows.",
        {"query": STR},
    ),
    _tool("read_log", "Read the team's shared decision log (free text), oldest first.", {"limit": INT}),
    _tool("write_log", "Append an entry to the team's shared decision log.", {"text": STR}),
]


class TwinTools:
    tools = TWIN_TOOLS

    def __init__(self, path: Path, actor: str):
        self.twin = Twin(path)
        self.actor = actor

    def call(self, name: str, args: Args) -> Any:
        t = self.twin
        if name == "get_overview":
            return t.overview()
        if name == "get_product":
            return t.position(args["sku"])
        if name == "get_group":
            return t.group(args["group"])
        if name == "project":
            return t.project(
                args["sku"], max(1, args["horizon_days"]), args["extra_units"], args["due_in_days"] or None
            )
        if name == "record_accepted_order":
            return t.record(
                "accept_order", {k: args[k] for k in ("sku", "qty", "due_in_days")}, self.actor, args["note"]
            )
        if name == "record_downtime":
            payload = {k: args[k] for k in ("group", "from_day", "to_day", "capacity_fraction")}
            return t.record("downtime", payload, self.actor, args["note"])
        if name == "record_note":
            return t.record("note", {}, self.actor, args["text"])
        if name == "list_events":
            return t.events(limit=args["limit"] or None)
        raise KeyError(f"unknown tool {name}")


class Workbench(TwinTools):
    """Everything a twin can answer: the eval's tools, the extras, and supply tools if it has materials."""

    def __init__(self, path: Path, actor: str):
        super().__init__(path, actor)
        self.ro = connect(path, readonly=True)
        supplied = self.twin.db.execute("SELECT EXISTS (SELECT 1 FROM material)").fetchone()[0]
        self.tools = TWIN_TOOLS + EXTRA_TOOLS + (SUPPLY_TOOLS if supplied else [])

    def call(self, name: str, args: Args) -> Any:
        t = self.twin
        if name == "search":
            return t.search(args["text"])
        if name == "simulate":
            return t.simulate(
                args["sku"],
                max(1, args["horizon_days"]),
                args["extra_units"],
                args["due_in_days"] or None,
                service_level=args["service_level"],
            )
        if name == "run_sql":
            return _query(self.ro, args["query"])
        if name == "get_product_on":
            return t.position(args["sku"], args["date"])
        if name == "get_history":
            return t.history(args["kind"], args["id"], args["months"] or 12)
        if name == "get_allocation":
            return t.allocation(args["month"] or None)
        if name == "get_changes":
            return t.changes(args["since"])
        if name == "close_accepted_order":
            return t.record("close_order", {k: args[k] for k in ("order", "outcome")}, self.actor, args["note"])
        if name == "get_material":
            return t.material(args["material"])
        if name == "get_supplier":
            return t.supplier(args["supplier"])
        if name == "supplier_delay":
            return t.supplier_delay(args["supplier"], args["delay_days"], max(1, args["horizon_days"]))
        if name == "get_capital":
            return t.capital()
        return super().call(name, args)


def _query(db: sqlite3.Connection, query: str) -> Args:
    """Run one read-only query, stopped after `QUERY_SECONDS` so a runaway join cannot stall the server."""
    deadline = time.monotonic() + QUERY_SECONDS
    db.set_progress_handler(lambda: time.monotonic() > deadline, 10_000)
    try:
        cursor = db.execute(query)
        rows = cursor.fetchmany(MAX_ROWS + 1)
    except sqlite3.OperationalError as e:
        if str(e) == "interrupted":
            raise TimeoutError(f"query stopped after {QUERY_SECONDS} s; narrow it or add a LIMIT") from None
        raise
    finally:
        db.set_progress_handler(None, 0)
    out = {"columns": [d[0] for d in cursor.description or []], "rows": rows[:MAX_ROWS]}
    if len(rows) > MAX_ROWS:
        out["truncated"] = True
    return out


class RawTools:
    tools = RAW_TOOLS

    def __init__(self, path: Path, actor: str):
        self.ro = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.rw = sqlite3.connect(path)
        self.actor = actor

    def call(self, name: str, args: Args) -> Any:
        if name == "list_tables":
            names = [
                r[0]
                for r in self.ro.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            return {n: self.ro.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
        if name == "describe_table":
            cur = self.ro.execute(f'SELECT * FROM "{args["table"]}" LIMIT 3')
            return {"columns": [d[0] for d in cur.description], "first_rows": cur.fetchall()}
        if name == "run_sql":
            return _query(self.ro, args["query"])
        if name == "read_log":
            rows = self.ro.execute("SELECT recorded_at, author, text FROM notes ORDER BY id").fetchall()
            return rows[-args["limit"] :] if args["limit"] else rows
        if name == "write_log":
            self.rw.execute(
                "INSERT INTO notes (recorded_at, author, text) VALUES (?,?,?)",
                (datetime.now(UTC).isoformat(timespec="seconds"), self.actor, args["text"]),
            )
            self.rw.commit()
            return {"ok": True}
        raise KeyError(f"unknown tool {name}")


SQL_TOOLS = ("list_tables", "describe_table", "run_sql")


class HybridTools:
    tools = TWIN_TOOLS + [t for t in RAW_TOOLS if t["name"] in SQL_TOOLS]

    def __init__(self, path: Path, actor: str):
        self.twin = TwinTools(path, actor)
        self.raw = RawTools(path.parent / "raw.db", actor)

    def call(self, name: str, args: Args) -> Any:
        if name in SQL_TOOLS:
            return self.raw.call(name, args)
        return self.twin.call(name, args)


ARMS = {"twin": TwinTools, "raw": RawTools, "hybrid": HybridTools}


def run_tool(arm: TwinTools | RawTools | HybridTools, name: str, args: Args) -> tuple[str, bool]:
    """Run one tool call. Failures go back to the model as an error result, not an exception."""
    try:
        return json.dumps(arm.call(name, args), default=str)[:MAX_RESULT_CHARS], False
    except Exception as e:
        return f"Error: {type(e).__name__}: {e}", True
