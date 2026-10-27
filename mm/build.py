"""Build both worlds from the same source data.

twin.db  - the manufacturer model (structured, persistent state + event log)
raw.db   - the same source tables loaded as delivered, plus a shared notes log;
           this is what an LLM gets today without a model of the company
"""
import csv
import sqlite3
import sys
from pathlib import Path

from mm import ingest_supplygraph, twin

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"

RAW_TABLES = {
    "production_units": "Unit__Production.csv",
    "factory_issue_units": "Unit__Factory_Issue.csv",
    "delivery_to_distributor_units": "Unit__Delivery_To_distributor.csv",
    "sales_order_units": "Unit__Sales_Order.csv",
    "production_weight_tons": "Weight__Production.csv",
    "sales_order_weight_tons": "Weight__Sales_Order.csv",
    "product_groups": "Nodes__Node_Types_(Product_Group_and_Subgroup).csv",
    "product_plant_storage": "Nodes__Nodes_Type_(Plant_&_Storage).csv",
}


def build_raw(path):
    db = sqlite3.connect(path)
    for table, name in RAW_TABLES.items():
        with open(ingest_supplygraph.RAW / name, newline="") as f:
            rows = list(csv.reader(f))
        cols = ", ".join(f'"{c}"' for c in rows[0])
        db.execute(f'CREATE TABLE "{table}" ({cols})')
        marks = ", ".join("?" for _ in rows[0])
        db.executemany(f'INSERT INTO "{table}" VALUES ({marks})', rows[1:])
    db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT, author TEXT, text TEXT)")
    db.commit()
    return db


def main():
    BUILD.mkdir(exist_ok=True)
    for name in ("twin.db", "raw.db"):
        (BUILD / name).unlink(missing_ok=True)
    canonical = ingest_supplygraph.load()
    twin.build(canonical, BUILD / "twin.db").close()
    build_raw(BUILD / "raw.db").close()
    t = twin.Twin(BUILD / "twin.db")
    print(f"built {BUILD/'twin.db'}: {len(t.skus())} SKUs, as of {t.meta('as_of')}")
    print(f"built {BUILD/'raw.db'}: {len(RAW_TABLES)} source tables + notes")
    for issue in t.overview()["data_issues"]:
        print("data issue:", issue)


if __name__ == "__main__":
    sys.exit(main())
