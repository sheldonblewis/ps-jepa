"""A synthetic manufacturer of any size, for load tests and for tests that need known structure.

Demand has a weekly cycle and lognormal noise. Production follows a smoothed demand signal and
stops on the seventh day; goods reach storage a day after they are made; deliveries are limited
by both open orders and stock on hand. Nothing here is fitted to real data.

With `materials`, the company also buys: each product uses a few materials, each material has
one supplier, and every material is reordered every couple of weeks with a lognormal delay on
delivery. The orders are sized to the materials' average use, not to the day-by-day output, so
material stock drifts; this supply side exists to measure speed at scale, not to be realistic.

    python -m mm.synth build/synthetic.db --skus 2000 --days 1095 --materials 8000
"""

import argparse
from collections.abc import Iterator
from datetime import date, timedelta
from itertools import repeat
from pathlib import Path

import numpy as np

from mm import store
from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream

START = date(2022, 1, 1)
SKUS_PER_GROUP = 250
MATERIALS_PER_SUPPLIER = 40
MATERIALS_PER_PRODUCT = 8


def generate(skus: int, days: int, seed: int = 0, materials: int = 0) -> Canonical:
    rng = np.random.default_rng(seed)
    ids = [f"SKU{i:06d}" for i in range(skus)]
    groups = [f"G{i // SKUS_PER_GROUP:03d}" for i in range(skus)]
    tons = np.round(rng.uniform(0.002, 0.03, skus), 6)
    base = rng.lognormal(mean=6.0, sigma=1.0, size=skus)
    upstream = _supply(np.random.default_rng(seed + 1), ids, base, days, materials) if materials else None
    return Canonical(
        upstream=upstream,
        skus=[
            {"id": sku, "source_column": sku, "group": group, "subgroup": f"{group}-{i % 4}", "ton_per_unit": ton}
            for i, (sku, group, ton) in enumerate(zip(ids, groups, tons.tolist(), strict=True))
        ],
        flows=_flows(rng, ids, base, days),
        source=f"synthetic: {skus} SKUs x {days} days, seed {seed}",
    )


def _supply(rng: np.random.Generator, ids: list[str], base: np.ndarray, days: int, count: int) -> Upstream:
    names = [f"MAT{i:06d}" for i in range(count)]
    suppliers = [f"SUP{i:04d}" for i in range(-(-count // MATERIALS_PER_SUPPLIER))]
    lead = rng.integers(5, 41, count)
    cost = np.round(rng.lognormal(1.0, 1.0, count), 2)
    picks = rng.integers(0, count, (len(ids), MATERIALS_PER_PRODUCT))
    qty = rng.integers(1, 4, picks.shape)
    use = np.zeros(count)
    np.add.at(use, picks, qty * base[:, None])
    bom = {(ids[p], names[m]): float(q) for p, row in enumerate(picks) for m, q in zip(row, qty[p], strict=True)}
    return Upstream(
        suppliers=[Supplier(s, "synthetic") for s in suppliers],
        materials=[
            Material(name, suppliers[i // MATERIALS_PER_SUPPLIER], float(cost[i]), int(lead[i]), float(use[i] * 30))
            for i, name in enumerate(names)
        ],
        bom=[Requirement(sku, material, q) for (sku, material), q in bom.items()],
        orders=_orders(rng, names, use, lead, days),
    )


def _orders(rng: np.random.Generator, names: list[str], use: np.ndarray, lead: np.ndarray, days: int) -> Iterator:
    """Every material reordered every 10 to 20 days; each order arrives late by a lognormal number of days."""
    number = 0
    for i, name in enumerate(names):
        day = int(rng.integers(0, 10))
        while day < days:
            gap = int(rng.integers(10, 21))
            arrives = day + int(lead[i]) + int(rng.lognormal(0.5, 1.0))
            number += 1
            yield PurchaseOrder(
                f"PO{number:09d}",
                name,
                (START + timedelta(days=day)).isoformat(),
                (START + timedelta(days=day + int(lead[i]))).isoformat(),
                float(np.ceil(use[i] * gap)),
                (START + timedelta(days=arrives)).isoformat() if arrives < days else None,
            )
            day += gap


def _flows(rng: np.random.Generator, ids: list[str], base: np.ndarray, days: int) -> Iterator[Flow]:
    n = len(ids)
    expected = base.copy()
    made_yesterday = np.zeros(n)
    storage = base * 3
    backlog = np.zeros(n)
    for t in range(days):
        day = (START + timedelta(days=t)).isoformat()
        weekly = 1 + 0.25 * np.sin(2 * np.pi * (t % 7) / 7)
        ordered = np.round(base * weekly * rng.lognormal(0.0, 0.35, n))
        expected = 0.9 * expected + 0.1 * ordered
        made = np.zeros(n) if t % 7 == 6 else np.round(expected * 7 / 6 * rng.uniform(0.9, 1.1, n))
        issued = made_yesterday
        storage += issued
        backlog += ordered
        delivered = np.minimum(storage, backlog)
        storage -= delivered
        backlog -= delivered
        made_yesterday = made
        yield from map(Flow, ids, repeat(day), made.tolist(), issued.tolist(), delivered.tolist(), ordered.tolist())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", type=Path)
    ap.add_argument("--skus", type=int, default=2000)
    ap.add_argument("--days", type=int, default=1095)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--materials", type=int, default=0)
    args = ap.parse_args()
    args.path.unlink(missing_ok=True)
    store.build(generate(args.skus, args.days, args.seed, args.materials), args.path).close()
    print(f"built {args.path}: {args.skus * args.days:,} flow rows")


if __name__ == "__main__":
    main()
