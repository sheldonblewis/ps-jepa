"""SQLite storage for the twin: schema, bulk build, and day-by-day appends.

Queries never scan a SKU's history. Each SKU keeps running totals and running minima in
`balance`, and each group keeps its daily tonnage in `group_day`, so reading a position costs
the same at ten thousand rows as at ten million. Both tables are filled in one pass on build
and updated in place when a new day arrives, as is the current month's summary (`mm.history`).
"""

import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from mm import history, upstream
from mm.database import SCHEMA_VERSION, connect, transaction
from mm.records import Canonical, Flow

WINDOW_DAYS = 28
CAPACITY_PERCENTILE = 0.95
OPENING_BASIS = "smallest opening balance that keeps the running balance non-negative over the history"
CAPACITY_BASIS = (
    f"{int(CAPACITY_PERCENTILE * 100)}th percentile of rolling 7-day average group output; "
    "true capacity not in source data"
)

# The build writes a file nobody else has open yet, so it skips the journal; if it fails, the
# file is discarded and built again. Afterwards the twin switches to WAL for shared use.
BULK_LOAD = "PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF; PRAGMA temp_store = MEMORY;"
DURABLE = f"PRAGMA journal_mode = WAL; PRAGMA user_version = {SCHEMA_VERSION};"

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE sku (id TEXT PRIMARY KEY, source_column TEXT, grp TEXT, subgroup TEXT, ton_per_unit REAL);
CREATE INDEX sku_grp ON sku (grp);
CREATE TABLE location (sku TEXT, plant TEXT, storage TEXT);
CREATE TABLE day (date TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE flow (sku TEXT REFERENCES sku, date TEXT REFERENCES day,
                   production REAL, factory_issue REAL, delivery REAL, sales_order REAL,
                   PRIMARY KEY (sku, date)) WITHOUT ROWID;
CREATE TABLE balance (sku TEXT PRIMARY KEY REFERENCES sku, made REAL, issued REAL, delivered REAL, ordered REAL,
                      factory_low REAL, storage_low REAL, backlog_low REAL) WITHOUT ROWID;
CREATE TABLE group_day (grp TEXT, date TEXT, tons REAL, PRIMARY KEY (grp, date)) WITHOUT ROWID;
CREATE TABLE assumption (key TEXT PRIMARY KEY, value REAL, basis TEXT);
CREATE TABLE data_issue (text TEXT);
CREATE TABLE event (id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT, actor TEXT, kind TEXT,
                    payload TEXT, note TEXT, model_date TEXT);
CREATE INDEX event_kind ON event (kind);
"""

# The lowest point each running balance reaches, floored at zero: its negation is the opening
# balance the history implies.
BALANCES = """
INSERT INTO balance
SELECT sku, SUM(production), SUM(factory_issue), SUM(delivery), SUM(sales_order),
       MIN(0, MIN(factory_run)), MIN(0, MIN(storage_run)), MIN(0, MIN(backlog_run))
FROM (
    SELECT sku, production, factory_issue, delivery, sales_order,
           SUM(production - factory_issue) OVER history AS factory_run,
           SUM(factory_issue - delivery) OVER history AS storage_run,
           SUM(sales_order - delivery) OVER history AS backlog_run
    FROM flow
    {where}
    WINDOW history AS (PARTITION BY sku ORDER BY date)
)
GROUP BY sku
"""

ADVANCE_BALANCE = """
UPDATE balance SET
    made = made + :production,
    issued = issued + :factory_issue,
    delivered = delivered + :delivery,
    ordered = ordered + :sales_order,
    factory_low = MIN(factory_low, made + :production - issued - :factory_issue),
    storage_low = MIN(storage_low, issued + :factory_issue - delivered - :delivery),
    backlog_low = MIN(backlog_low, ordered + :sales_order - delivered - :delivery)
WHERE sku = :sku
"""

GROUP_TONS = """
SELECT s.grp, f.date, SUM(f.production * COALESCE(s.ton_per_unit, 0))
FROM flow f JOIN sku s ON s.id = f.sku
GROUP BY s.grp, f.date
"""

# Driven from `sku` so each lookup uses the (sku, date) key; filtering `flow` by date alone
# would scan the whole table.
GROUP_TONS_ON = """
SELECT s.grp, :date, SUM(f.production * COALESCE(s.ton_per_unit, 0))
FROM sku s CROSS JOIN flow f ON f.sku = s.id AND f.date = :date
GROUP BY s.grp
"""

# Rows of the days being restated whose figures differ from what is recorded.
CHANGED = """
CREATE TEMP TABLE changed AS
SELECT f.sku, f.date, COALESCE(c.production, 0) AS production, COALESCE(c.factory_issue, 0) AS factory_issue,
       COALESCE(c.delivery, 0) AS delivery, COALESCE(c.sales_order, 0) AS sales_order
FROM flow f
JOIN (SELECT DISTINCT date FROM temp.corrected) d ON d.date = f.date
LEFT JOIN temp.corrected c ON c.sku = f.sku AND c.date = f.date
WHERE (f.production, f.factory_issue, f.delivery, f.sales_order)
      IS NOT (COALESCE(c.production, 0), COALESCE(c.factory_issue, 0), COALESCE(c.delivery, 0),
              COALESCE(c.sales_order, 0))
"""

OPENINGS = """
INSERT OR REPLACE INTO assumption
SELECT 'opening_factory_stock:' || sku, -factory_low, :basis FROM balance
UNION ALL SELECT 'opening_storage_stock:' || sku, -storage_low, :basis FROM balance
UNION ALL SELECT 'opening_backlog:' || sku, -backlog_low, :basis FROM balance
"""


def build(canonical: Canonical, path: Path | str) -> sqlite3.Connection:
    """Create the database at `path` from canonical records. Flows may be a generator."""
    db = connect(path, new=True)
    db.executescript(BULK_LOAD + SCHEMA + upstream.SCHEMA + history.SCHEMA + history.UNIT_VALUE)
    with transaction(db):
        _load(db, canonical)
    db.executescript(DURABLE)
    return db


def _load(db: sqlite3.Connection, canonical: Canonical) -> None:
    db.executemany("INSERT INTO sku VALUES (:id, :source_column, :group, :subgroup, :ton_per_unit)", canonical.skus)
    db.executemany("INSERT INTO location VALUES (:sku, :plant, :storage)", canonical.locations)
    # Rows arrive in date order but are stored by SKU; staging them and loading sorted keeps the
    # build sequential instead of scattering writes across the table.
    db.execute("CREATE TEMP TABLE staged (sku, date, production, factory_issue, delivery, sales_order)")
    db.executemany("INSERT INTO staged VALUES (?, ?, ?, ?, ?, ?)", canonical.flows)
    db.execute("INSERT INTO day SELECT DISTINCT date FROM staged ORDER BY date")
    db.execute("INSERT INTO flow SELECT * FROM staged ORDER BY sku, date")
    db.execute("DROP TABLE staged")
    db.executemany("INSERT INTO data_issue VALUES (?)", [(issue,) for issue in canonical.data_issues])
    db.execute(BALANCES.format(where=""))
    db.execute("INSERT INTO group_day " + GROUP_TONS)
    first, last = db.execute("SELECT MIN(date), MAX(date) FROM day").fetchone()
    db.executemany(
        "INSERT INTO meta VALUES (?, ?)",
        [("as_of", last), ("history_start", first), ("source", canonical.source)],
    )
    _refresh_assumptions(db)
    if canonical.upstream:
        upstream.load(db, canonical.upstream)
    history.summarise_from(db)


def append_day(db: sqlite3.Connection, date: str, flows: Iterable[Flow]) -> None:
    """Add one day of flows and bring every derived table up to date.

    SKUs missing from `flows` are recorded with zero flows, so each SKU has a row for every day.
    """
    (as_of,) = db.execute("SELECT value FROM meta WHERE key = 'as_of'").fetchone()
    if date <= as_of:
        raise ValueError(f"{date} is not after the last recorded day, {as_of}")
    given = {flow.sku: flow for flow in flows}
    known = [sku for (sku,) in db.execute("SELECT id FROM sku")]
    if unknown := given.keys() - set(known):
        raise KeyError(f"unknown SKUs: {sorted(unknown)[:5]}")
    if wrong := [flow.sku for flow in given.values() if flow.date != date]:
        raise ValueError(f"flows dated other than {date}: {wrong[:5]}")
    records = [(given.get(sku) or Flow(sku, date))._asdict() for sku in known]
    with transaction(db):
        db.execute("INSERT INTO day VALUES (?)", (date,))
        db.executemany(
            "INSERT INTO flow VALUES (:sku, :date, :production, :factory_issue, :delivery, :sales_order)", records
        )
        db.executemany(ADVANCE_BALANCE, records)
        db.execute("INSERT INTO group_day " + GROUP_TONS_ON, {"date": date})
        db.execute("UPDATE meta SET value = ? WHERE key = 'as_of'", (date,))
        _refresh_assumptions(db)
        history.summarise(db, date[:7])


def restate(db: sqlite3.Connection, flows: Iterable[Flow]) -> dict[str, Any]:
    """Replace recorded days with corrected figures and bring every derived table back in line.

    Each day present in `flows` replaces that day as recorded; as when a day is first appended, a
    SKU missing from it is taken as zero. Balances are recomputed for the SKUs whose figures
    changed, group output for the days that changed, and monthly summaries from the first of them.
    A recipe quantity that changed after a restated day keeps the use it had already frozen.
    """
    first, as_of = db.execute(
        "SELECT (SELECT value FROM meta WHERE key = 'history_start'), (SELECT value FROM meta WHERE key = 'as_of')"
    ).fetchone()
    with transaction(db):
        db.execute(
            "CREATE TEMP TABLE corrected (sku, date, production, factory_issue, delivery, sales_order, "
            "PRIMARY KEY (sku, date))"
        )
        db.executemany("INSERT OR REPLACE INTO corrected VALUES (?, ?, ?, ?, ?, ?)", flows)
        outside, unknown = db.execute(
            "SELECT (SELECT MIN(date) FROM corrected WHERE date NOT BETWEEN ?1 AND ?2), "
            "       (SELECT MIN(sku) FROM corrected WHERE sku NOT IN (SELECT id FROM sku))",
            (first, as_of),
        ).fetchone()
        if outside:
            raise ValueError(f"{outside} is not a recorded day; only days from {first} to {as_of} can be restated")
        if unknown:
            raise KeyError(f"unknown SKU {unknown!r}")
        db.execute(CHANGED)
        db.execute(
            "UPDATE flow SET production = c.production, factory_issue = c.factory_issue, delivery = c.delivery, "
            "sales_order = c.sales_order FROM temp.changed c WHERE c.sku = flow.sku AND c.date = flow.date"
        )
        touched = "WHERE sku IN (SELECT sku FROM temp.changed)"
        db.execute(f"DELETE FROM balance {touched}")
        db.execute(BALANCES.format(where=touched))
        days = [d for (d,) in db.execute("SELECT DISTINCT date FROM temp.changed ORDER BY date")]
        db.execute("DELETE FROM group_day WHERE date IN (SELECT date FROM temp.changed)")
        for day in days:
            db.execute("INSERT INTO group_day " + GROUP_TONS_ON, {"date": day})
        if days:
            _refresh_assumptions(db)
            history.summarise_from(db, days[0][:7])
        rows, skus = db.execute("SELECT COUNT(*), COUNT(DISTINCT sku) FROM temp.changed").fetchone()
        for table in ("corrected", "changed"):
            db.execute(f"DROP TABLE temp.{table}")
    return {"rows": rows, "products": skus, "days": len(days), "first_day": days[0] if days else None}


def _refresh_assumptions(db: sqlite3.Connection) -> None:
    db.execute(OPENINGS, {"basis": OPENING_BASIS})
    series: dict[str, list[float]] = {}
    for group, tons in db.execute("SELECT grp, tons FROM group_day ORDER BY grp, date"):
        series.setdefault(group, []).append(tons)
    db.executemany(
        "INSERT OR REPLACE INTO assumption VALUES (?, ?, ?)",
        [(f"group_capacity_tons_per_day:{group}", capacity(tons), CAPACITY_BASIS) for group, tons in series.items()],
    )


def capacity(daily_tons: list[float]) -> float:
    """A group's capacity, taken as a high percentile of its rolling 7-day average output."""
    weekly = sorted(sum(daily_tons[i : i + 7]) / 7 for i in range(max(1, len(daily_tons) - 6)))
    return weekly[min(len(weekly) - 1, int(CAPACITY_PERCENTILE * len(weekly)))]
