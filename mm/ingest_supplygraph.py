"""Adapter: SupplyGraph raw CSVs -> canonical records the twin is built from.

Only this file knows SupplyGraph's layout. A different company's data needs a
different adapter that emits the same canonical shape (see `Canonical`).
"""
import csv
from dataclasses import dataclass, field
from pathlib import Path

RAW = Path(__file__).resolve().parent.parent / "data" / "raw" / "supplygraph"

FLOW_FILES = {
    "production": "Production.csv",
    "factory_issue": "Factory_Issue.csv",
    "delivery": "Delivery_To_distributor.csv",
    "sales_order": "Sales_Order.csv",
}
WEIGHT_FILES = {"production": "Weight__Production.csv"}


@dataclass
class Canonical:
    skus: list = field(default_factory=list)          # {id, source_column, group, subgroup, ton_per_unit}
    locations: list = field(default_factory=list)     # {sku, plant, storage}
    flows: list = field(default_factory=list)         # {sku, date, production, factory_issue, delivery, sales_order}
    data_issues: list = field(default_factory=list)   # human-readable notes about the source data


def _rows(name):
    with open(RAW / name, newline="") as f:
        return list(csv.reader(f))


def _num(x):
    return float(x) if x not in ("", None) else 0.0


def load(raw_dir=None):
    global RAW
    if raw_dir:
        RAW = Path(raw_dir)
    out = Canonical()

    header = _rows("Unit__Production.csv")[0][1:]
    groups = {}
    for node, group, subgroup in _rows("Nodes__Node_Types_(Product_Group_and_Subgroup).csv")[1:]:
        groups.setdefault(node, (group, subgroup))

    # SupplyGraph lists POP001L12P twice; pandas-style export suffixed the second column ".1".
    sku_ids = {}
    for col in header:
        if col.endswith(".1"):
            base = col[:-2]
            sku_ids[col] = f"{base}-B"
            out.data_issues.append(
                f"source lists SKU {base} twice with different flow data; second column '{col}' modelled as separate SKU {base}-B"
            )
        else:
            sku_ids[col] = col

    weight_hdr, *weight_rows = _rows("Weight__Production.csv")
    unit_rows = _rows("Unit__Production.csv")[1:]
    for j, col in enumerate(header, start=1):
        ratios = [
            _num(w[j]) / _num(u[j])
            for w, u in zip(weight_rows, unit_rows)
            if _num(u[j]) > 0 and _num(w[j]) > 0
        ]
        base = col[:-2] if col.endswith(".1") else col
        group, subgroup = groups.get(base, ("?", "?"))
        out.skus.append({
            "id": sku_ids[col],
            "source_column": col,
            "group": group,
            "subgroup": subgroup,
            "ton_per_unit": round(sorted(ratios)[len(ratios) // 2], 6) if ratios else None,
        })
        if not ratios:
            out.data_issues.append(f"SKU {sku_ids[col]} never produced in the period; unit weight unknown")

    seen = set()
    for node, plant, storage in _rows("Nodes__Nodes_Type_(Plant_&_Storage).csv")[1:]:
        key = (node, plant, storage)
        if key in seen:
            continue
        seen.add(key)
        out.locations.append({"sku": node, "plant": plant, "storage": storage.replace(".0", "")})

    tables = {}
    for flow, suffix in FLOW_FILES.items():
        rows = _rows(f"Unit__{suffix}")
        assert rows[0][1:] == header, f"column mismatch in {suffix}"
        tables[flow] = rows[1:]

    days = len(tables["production"])
    for t in range(days):
        date = tables["production"][t][0][:10]
        for j, col in enumerate(header, start=1):
            rec = {"sku": sku_ids[col], "date": date}
            for flow in FLOW_FILES:
                assert tables[flow][t][0][:10] == date
                rec[flow] = _num(tables[flow][t][j])
            out.flows.append(rec)
    return out
