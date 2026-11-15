"""A company as a directory of CSV exports, the form data leaves an ERP system in.

    products.csv         sku, group, subgroup, ton_per_unit, conversion_cost
    flows.csv            date, sku, production, factory_issue, delivery, sales_order
    suppliers.csv        supplier, spend_area
    materials.csv        material, supplier, unit_cost, lead_days, opening_stock
    bom.csv              sku, material, qty
    purchase_orders.csv  reference, material, ordered, promised, qty, received

Only `products` and `flows` are required, and within a table only the first column, or the first
two for `flows` and `bom`. Dates are ISO (2024-03-31). Flows may arrive in any order and be any
size; they are read a row at a time.

`flows` may also be a directory of CSV files, one per day or per batch. Reading only some days
(`first_day`, `last_day`) skips every file named for a day outside them (`flows/2024-03-31.csv`)
without opening it, so a daily update reads one file however long the history is.

Exports rarely use these names. A `mapping.toml` beside the files renames them:

    source = "Acme, SAP export"
    data_issues = ["returns are netted against deliveries"]
    [flows]
    file = "MSEG_daily.csv"
    columns = { date = "Posting Date", sku = "Material", production = "Qty Produced" }
"""

import csv
import json
import tomllib
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream

MAPPING = "mapping.toml"
COLUMNS = {
    "products": ("sku", "group", "subgroup", "ton_per_unit", "conversion_cost"),
    "flows": ("date", "sku", "production", "factory_issue", "delivery", "sales_order"),
    "suppliers": ("supplier", "spend_area"),
    "materials": ("material", "supplier", "unit_cost", "lead_days", "opening_stock"),
    "bom": ("sku", "material", "qty"),
    "purchase_orders": ("reference", "material", "ordered", "promised", "qty", "received"),
}
REQUIRED = {"products": 1, "flows": 2, "suppliers": 1, "materials": 1, "bom": 2, "purchase_orders": 5}


def read(directory: Path | str, first_day: str = "", last_day: str = "9999-12-31") -> Canonical:
    """The company in `directory`, with flows only for days from `first_day` to `last_day`."""
    directory = Path(directory)
    mapping = tomllib.loads((directory / MAPPING).read_text()) if (directory / MAPPING).exists() else {}

    def rows(table: str, days: tuple[str, str] | None = None) -> Iterator[dict[str, str]]:
        return _rows(directory, table, mapping.get(table, {}), days)

    products = list(rows("products"))
    known = {p["sku"] for p in products}
    out = Canonical(
        skus=[
            {
                "id": p["sku"],
                "source_column": p["sku"],
                "group": p["group"] or "all",
                "subgroup": p["subgroup"] or p["group"] or "all",
                "ton_per_unit": _number(p, "ton_per_unit", None),
            }
            for p in products
        ],
        flows=(
            Flow(r["sku"], day, *(_number(r, c, 0.0) for c in COLUMNS["flows"][2:]))
            for r in rows("flows", (first_day, last_day))
            if first_day <= (day := _day(r, "date")) <= last_day and _check_known(r, "sku", known)
        ),
        data_issues=mapping.get("data_issues", []),
        source=mapping.get("source", f"tables in {directory.name}"),
    )
    if _file(directory, "materials", mapping.get("materials", {})).exists():
        materials = [
            Material(
                r["material"],
                r["supplier"],
                _number(r, "unit_cost", 0.0),
                int(_number(r, "lead_days", 0)),
                _number(r, "opening_stock", 0.0),
            )
            for r in rows("materials")
        ]
        stocked = {m.id for m in materials}
        out.upstream = Upstream(
            suppliers=[Supplier(r["supplier"], r["spend_area"]) for r in rows("suppliers")],
            materials=materials,
            bom=[
                Requirement(r["sku"], r["material"], _number(r, "qty", 1.0))
                for r in rows("bom")
                if _check_known(r, "sku", known) and _check_known(r, "material", stocked)
            ],
            orders=(
                PurchaseOrder(
                    r["reference"],
                    r["material"],
                    _day(r, "ordered"),
                    _day(r, "promised"),
                    _number(r, "qty", 0.0),
                    _day(r, "received") if r["received"] else None,
                )
                for r in rows("purchase_orders")
                if _check_known(r, "material", stocked)
            ),
            conversion_cost={p["sku"]: _number(p, "conversion_cost", 0.0) for p in products if p["conversion_cost"]},
        )
    return out


def write(canonical: Canonical, directory: Path | str) -> None:
    """Write a source out in the standard layout. Consumes `flows` and `orders` if they are generators."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    supply = canonical.upstream or Upstream()

    def save(table: str, rows: Any) -> None:
        with open(directory / f"{table}.csv", "w", newline="") as f:
            csv.writer(f).writerows([COLUMNS[table], *rows])

    notes = {"source": canonical.source, "data_issues": canonical.data_issues}
    (directory / MAPPING).write_text("".join(f"{key} = {json.dumps(value)}\n" for key, value in notes.items()))
    save(
        "products",
        (
            (s["id"], s["group"], s["subgroup"], _blank(s["ton_per_unit"]), _blank(supply.conversion_cost.get(s["id"])))
            for s in canonical.skus
        ),
    )
    save("flows", ((f.date, f.sku, *f[2:]) for f in canonical.flows))
    if canonical.upstream:
        save("suppliers", supply.suppliers)
        save("materials", supply.materials)
        save("bom", supply.bom)
        save("purchase_orders", ((*order[:5], _blank(order.received)) for order in supply.orders))


def _file(directory: Path, table: str, spec: dict[str, Any]) -> Path:
    return directory / spec.get("file", f"{table}.csv")


def _rows(
    directory: Path, table: str, spec: dict[str, Any], days: tuple[str, str] | None = None
) -> Iterator[dict[str, str]]:
    """Rows of one table under the standard column names, with the file and line kept for errors."""
    path = _file(directory, table, spec)
    if not path.exists():
        if (folder := path.with_suffix("")).is_dir():
            for part in sorted(folder.glob("*.csv")):
                if days is None or not _named_outside(part, *days):
                    yield from _file_rows(part, table, spec)
            return
        if table in ("products", "flows"):
            raise FileNotFoundError(f"{path} is required")
        return
    yield from _file_rows(path, table, spec)


def _named_outside(part: Path, first_day: str, last_day: str) -> bool:
    """Whether a partition file is named for a day outside the range. Other names are always read."""
    try:
        named = date.fromisoformat(part.stem).isoformat()
    except ValueError:
        return False
    return not first_day <= named <= last_day


def _file_rows(path: Path, table: str, spec: dict[str, Any]) -> Iterator[dict[str, str]]:
    renamed = spec.get("columns", {})
    theirs = {column: renamed.get(column, column) for column in COLUMNS[table]}
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = [theirs[c] for c in COLUMNS[table][: REQUIRED[table]] if theirs[c] not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"{path}: missing column(s) {missing}")
        for line in reader:
            row = {column: (line.get(name) or "").strip() for column, name in theirs.items()}
            row["at"] = f"{path}:{reader.line_num}"
            yield row


def _check_known(row: dict[str, str], column: str, known: set[str]) -> bool:
    """True, or an error naming the file and line, so it can sit in a comprehension's filter."""
    if row[column] not in known:
        raise ValueError(f"{row['at']}: unknown {column} {row[column]!r}")
    return True


def _number(row: dict[str, str], column: str, default: float | None) -> float | None:
    if not row[column]:
        return default
    try:
        return float(row[column])
    except ValueError:
        raise ValueError(f"{row['at']}: {column} is not a number: {row[column]!r}") from None


def _day(row: dict[str, str], column: str) -> str:
    try:
        return date.fromisoformat(row[column]).isoformat()
    except ValueError:
        raise ValueError(f"{row['at']}: {column} is not an ISO date: {row[column]!r}") from None


def _blank(value: Any) -> Any:
    return "" if value is None else value
