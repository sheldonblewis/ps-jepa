"""Reduce two public datasets to the small reference tables kept in `data/reference/`.

Neither source is redistributed here; download them, then run:

    python -m mm.derive willems "MSOM-06-038-R2 Data Set in Excel.xls"
    python -m mm.derive bpi BPIC19.jsonocel

Willems (2008), "Real-World Multiechelon Supply Chains Used for Inventory Optimization", M&SOM
10(1): 38 supply chains mapped at real companies. Chain 23 is a paint manufacturer; its stages
and links become `paint_stages.csv` and `paint_links.csv`. Reading the workbook needs `xlrd`.

BPI Challenge 2019 (van Dongen, 4TU.ResearchData, CC BY 4.0): a year of purchase orders at a
paints and coatings multinational. Each vendor's spread of order-to-receipt times becomes one row
of `vendor_lead_times.csv`.
"""

import csv
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from statistics import quantiles

REFERENCE = Path(__file__).resolve().parent.parent / "data" / "reference"

PAINT_CHAIN = 23
STAGE_KINDS = {"Part": "part", "Manuf": "make", "Retail": "product"}

ORDERED = "Create Purchase Order Item"
RECEIVED = "Record Goods Receipt"
# Spend areas that are bought for production, as opposed to resale, services or equipment.
MATERIAL_AREAS = {
    "Packaging",
    "Additives",
    "Latex & Monomers",
    "Solvents",
    "Pigments & Colorants",
    "Specialty Resins",
    "Commodity Resins",
    "Titanium Dioxides",
}
MIN_ITEMS = 50
PERCENTILES = (5, 10, 25, 50, 75, 90, 95)


def willems(workbook: Path | str, chain: int = PAINT_CHAIN) -> None:
    import xlrd

    book = xlrd.open_workbook(workbook)
    stages = book.sheet_by_name(f"{chain:02d}_SD")
    column = {name: i for i, name in enumerate(stages.row_values(0))}
    rows = []
    for r in range(1, stages.nrows):
        cell = stages.row_values(r)
        rows.append(
            [
                cell[column["Stage Name"]],
                STAGE_KINDS[cell[column["stageClassification"]]],
                cell[column["stageCost"]],
                int(cell[column["stageTime"]]),
                cell[column["avgDemand"]],
                cell[column["stdDevDemand"]],
            ]
        )
    links = book.sheet_by_name(f"{chain:02d}_LL")
    _write("paint_stages.csv", ["stage", "kind", "cost", "days", "daily_demand", "daily_demand_sd"], rows)
    _write("paint_links.csv", ["source", "destination"], [links.row_values(r)[:2] for r in range(1, links.nrows)])


def bpi(log: Path | str) -> None:
    ordered: dict[str, datetime] = {}
    received: dict[str, datetime] = {}
    vendor_of: dict[str, str] = {}
    areas: dict[str, Counter[str]] = defaultdict(Counter)
    for event in _events(log):
        item, when = event["cID"], datetime.fromisoformat(event["ocel:timestamp"])
        if event["ocel:activity"] == ORDERED:
            ordered[item] = when
            vendor_of[item] = event["cVendor"]
            areas[event["cVendor"]][event["cSpendAreaText"]] += 1
        elif event["ocel:activity"] == RECEIVED:
            received[item] = min(when, received.get(item, when))

    days: dict[str, list[float]] = defaultdict(list)
    for item, when in ordered.items():
        if item in received and received[item] >= when:
            days[vendor_of[item]].append((received[item] - when).total_seconds() / 86400)

    rows = []
    for vendor, leads in sorted(days.items()):
        area = areas[vendor].most_common(1)[0][0]
        if len(leads) >= MIN_ITEMS and area in MATERIAL_AREAS:
            cuts = quantiles(leads, n=100, method="inclusive")
            rows.append([vendor, area, len(leads), *(round(cuts[p - 1], 2) for p in PERCENTILES)])
    _write("vendor_lead_times.csv", ["vendor", "spend_area", "items", *(f"p{p:02d}" for p in PERCENTILES)], rows)


def _events(log: Path | str) -> Iterator[dict[str, str]]:
    """Events of the OCEL JSON export, read a line at a time; the file is too large to parse whole."""
    wanted = ("ocel:activity", "ocel:timestamp", "cID", "cVendor", "cSpendAreaText")
    event: dict[str, str] = {}
    with open(log, encoding="utf-8") as lines:
        for line in lines:
            if line.lstrip().startswith('"ocel:events"'):
                break
        for line in lines:
            text = line.strip().rstrip(",")
            if text.startswith('"ocel:objects"'):
                return
            if text.startswith('"ocel:omap"'):
                if len(event) == len(wanted):
                    yield event
                event = {}
                continue
            key, _, value = text.partition(": ")
            if key.strip('"') in wanted:
                event[key.strip('"')] = json.loads(value)


def _write(name: str, header: list[str], rows: list[list]) -> None:
    REFERENCE.mkdir(parents=True, exist_ok=True)
    with open(REFERENCE / name, "w", newline="") as f:
        csv.writer(f).writerows([header, *rows])
    print(f"wrote {REFERENCE / name}: {len(rows)} rows")


if __name__ == "__main__":
    {"willems": willems, "bpi": bpi}[sys.argv[1]](sys.argv[2])
