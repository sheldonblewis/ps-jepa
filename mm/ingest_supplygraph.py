"""SupplyGraph CSVs to canonical records. The only dataset-specific code in the project."""

import csv
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

from mm.upstream import Upstream

RAW = Path(__file__).resolve().parent.parent / "data" / "raw" / "supplygraph"

FLOWS = {
    "production": "Unit__Production.csv",
    "factory_issue": "Unit__Factory_Issue.csv",
    "delivery": "Unit__Delivery_To_distributor.csv",
    "sales_order": "Unit__Sales_Order.csv",
}
GROUPS = "Nodes__Node_Types_(Product_Group_and_Subgroup).csv"
LOCATIONS = "Nodes__Nodes_Type_(Plant_&_Storage).csv"
WEIGHTS = "Weight__Production.csv"
DUPLICATE_SUFFIX = ".1"
SOURCE = "SupplyGraph (Wasi et al. 2024), FMCG manufacturer, Bangladesh"


class Flow(NamedTuple):
    sku: str
    date: str
    production: float = 0.0
    factory_issue: float = 0.0
    delivery: float = 0.0
    sales_order: float = 0.0


@dataclass
class Canonical:
    """Dataset-independent records the twin is built from. `flows` may be a generator."""

    skus: list[dict[str, Any]] = field(default_factory=list)
    locations: list[dict[str, Any]] = field(default_factory=list)
    flows: Iterable[Flow] = field(default_factory=list)
    data_issues: list[str] = field(default_factory=list)
    source: str = ""
    upstream: Upstream | None = None


def read_csv(path: Path) -> list[list[str]]:
    with open(path, newline="") as f:
        return list(csv.reader(f))


def number(cell: str) -> float:
    return float(cell) if cell else 0.0


def base_column(column: str) -> str:
    return column.removesuffix(DUPLICATE_SUFFIX)


def median(values: list[float]) -> float:
    return sorted(values)[len(values) // 2]


def load(raw: Path | str = RAW) -> Canonical:
    raw = Path(raw)
    out = Canonical(source=SOURCE)

    production = read_csv(raw / FLOWS["production"])
    columns = production[0][1:]

    group_of = {}
    for node, group, subgroup in read_csv(raw / GROUPS)[1:]:
        group_of.setdefault(node, (group, subgroup))

    sku_of = {}
    for column in columns:
        if column.endswith(DUPLICATE_SUFFIX):
            base = base_column(column)
            sku_of[column] = f"{base}-B"
            out.data_issues.append(
                f"source lists SKU {base} twice with different flow data; "
                f"second column '{column}' modelled as separate SKU {base}-B"
            )
        else:
            sku_of[column] = column

    weights = read_csv(raw / WEIGHTS)[1:]
    for j, column in enumerate(columns, start=1):
        ratios = [
            number(w[j]) / number(u[j])
            for w, u in zip(weights, production[1:], strict=True)
            if number(u[j]) > 0 and number(w[j]) > 0
        ]
        group, subgroup = group_of.get(base_column(column), ("?", "?"))
        out.skus.append(
            {
                "id": sku_of[column],
                "source_column": column,
                "group": group,
                "subgroup": subgroup,
                "ton_per_unit": round(median(ratios), 6) if ratios else None,
            }
        )
        if not ratios:
            out.data_issues.append(f"SKU {sku_of[column]} never produced in the period; unit weight unknown")

    seen = set()
    for node, plant, storage in read_csv(raw / LOCATIONS)[1:]:
        if (node, plant, storage) not in seen:
            seen.add((node, plant, storage))
            out.locations.append({"sku": node, "plant": plant, "storage": storage.removesuffix(".0")})

    tables = {}
    for flow, name in FLOWS.items():
        header, *rows = read_csv(raw / name)
        if header[1:] != columns:
            raise ValueError(f"column mismatch in {name}")
        tables[flow] = rows

    for t, row in enumerate(tables["production"]):
        date = row[0][:10]
        for flow in FLOWS:
            if tables[flow][t][0][:10] != date:
                raise ValueError(f"date mismatch in {FLOWS[flow]} on row {t}")
        for j, column in enumerate(columns, start=1):
            out.flows.append(Flow(sku_of[column], date, *(number(tables[flow][t][j]) for flow in FLOWS)))
    return out
