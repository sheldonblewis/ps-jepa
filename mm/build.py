"""Build the twin and the raw-table database the eval arms read from."""

import sqlite3
from pathlib import Path

from mm import ingest_supplygraph, store, twin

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


def build_raw(path: Path, raw: Path | str = ingest_supplygraph.RAW) -> sqlite3.Connection:
    """Load the source CSVs as delivered, untyped, plus the free-text log the raw arm writes to."""
    db = sqlite3.connect(path)
    for table, name in RAW_TABLES.items():
        header, *rows = ingest_supplygraph.read_csv(Path(raw) / name)
        columns = ", ".join(f'"{c}"' for c in header)
        db.execute(f'CREATE TABLE "{table}" ({columns})')
        db.executemany(f'INSERT INTO "{table}" VALUES ({", ".join("?" * len(header))})', rows)
    db.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, recorded_at TEXT, author TEXT, text TEXT)")
    db.commit()
    return db


def main() -> None:
    BUILD.mkdir(exist_ok=True)
    for name in ("twin.db", "raw.db"):
        (BUILD / name).unlink(missing_ok=True)
    store.build(ingest_supplygraph.load(), BUILD / "twin.db").close()
    build_raw(BUILD / "raw.db").close()

    model = twin.Twin(BUILD / "twin.db")
    print(f"built {BUILD / 'twin.db'}: {len(model.skus())} SKUs, as of {model.meta('as_of')}")
    print(f"built {BUILD / 'raw.db'}: {len(RAW_TABLES)} source tables + notes")
    for issue in model.overview()["data_issues"]:
        print("data issue:", issue)


if __name__ == "__main__":
    main()
