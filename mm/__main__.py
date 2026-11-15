"""Build a twin from a directory of exported tables, keep it up to date, and serve it.

    python -m mm build  exports/ twin.db     # first load
    python -m mm update exports/ twin.db     # apply whatever is new; safe to run on a schedule
    python -m mm restate exports/ twin.db --from 2024-11-01   # re-read days that were corrected
    python -m mm show   twin.db              # what the twin holds
    python -m mm serve  twin.db              # tools for an MCP client
    python -m mm ui     twin.db              # tables and charts at http://127.0.0.1:8321

The layout of `exports/` is described in `mm/tables.py`.
"""

import argparse
import json
import logging
from datetime import date, timedelta
from pathlib import Path

from mm import dashboard, database, store, sync, tables
from mm.twin import Twin


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mm", description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "update", "restate"):
        command = commands.add_parser(name)
        command.add_argument("source", type=Path)
        command.add_argument("twin", type=Path)
        if name == "restate":
            command.add_argument("--from", dest="first_day", required=True, help="first day to re-read (YYYY-MM-DD)")
            command.add_argument("--to", dest="last_day", default="9999-12-31", help="last day to re-read")
    for name in ("show", "serve", "ui"):
        commands.add_parser(name).add_argument("twin", type=Path)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")

    if args.command == "build":
        if args.twin.exists():
            parser.error(f"{args.twin} exists; use `update`, or delete it to rebuild")
        store.build(tables.read(args.source), args.twin).close()
    elif not args.twin.exists():
        parser.error(f"{args.twin} does not exist; use `build` first")

    if args.command == "update":
        db = database.connect(args.twin)
        (as_of,) = db.execute("SELECT value FROM meta WHERE key = 'as_of'").fetchone()
        first = (date.fromisoformat(as_of) + timedelta(days=1)).isoformat()
        print(json.dumps(sync.update(db, tables.read(args.source, first_day=first)), indent=2))
        db.close()
    elif args.command == "restate":
        db = database.connect(args.twin)
        (as_of,) = db.execute("SELECT value FROM meta WHERE key = 'as_of'").fetchone()
        source = tables.read(args.source, first_day=args.first_day, last_day=min(args.last_day, as_of))
        print(json.dumps(sync.restate(db, source), indent=2))
        db.close()
    elif args.command == "serve":
        try:
            from mm import serve
        except ImportError:
            parser.error("serving needs the mcp package: pip install -e '.[serve]'")
        serve.main(args.twin)
    elif args.command == "ui":
        dashboard.main(args.twin)
    else:
        print(json.dumps(summary(Twin(args.twin)), indent=2))


def summary(twin: Twin) -> dict:
    count = {
        table: twin.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for table in ("sku", "day", "flow", "supplier", "material", "purchase_order")
    }
    overview = twin.overview()
    return {
        "source": overview["source"],
        "from": overview["history_start"],
        "through": overview["as_of"],
        "products": count["sku"],
        "days": count["day"],
        "flow_rows": count["flow"],
        "suppliers": count["supplier"],
        "materials": count["material"],
        "purchase_orders": count["purchase_order"],
        "data_issues": overview["data_issues"],
    }


if __name__ == "__main__":
    main()
