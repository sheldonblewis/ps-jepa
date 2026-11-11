import csv
from dataclasses import dataclass, field
from pathlib import Path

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


@dataclass
class Canonical:
    skus: list = field(default_factory=list)
    locations: list = field(default_factory=list)
    flows: list = field(default_factory=list)
    data_issues: list = field(default_factory=list)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.reader(f))


def number(cell):
    return float(cell) if cell else 0.0


def base_column(column):
    return column.removesuffix(DUPLICATE_SUFFIX)


def median(values):
    return sorted(values)[len(values) // 2]


def load(raw=RAW):
    raw = Path(raw)
    out = Canonical()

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
            record = {"sku": sku_of[column], "date": date}
            record.update({flow: number(tables[flow][t][j]) for flow in FLOWS})
            out.flows.append(record)
    return out
