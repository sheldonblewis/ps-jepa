"""Build synthetic twins of increasing size and time the operations an agent calls.

python -m mm.bench            # products only
python -m mm.bench supply     # with suppliers, materials and purchase orders
"""

import statistics
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from mm import store, sync, synth
from mm.records import Canonical, Flow, Upstream
from mm.twin import Twin

SIZES = [(40, 221), (500, 1095), (2000, 1095), (5000, 1460)]
SUPPLY_SIZES = [(500, 1095, 2000), (2000, 1095, 8000), (5000, 1460, 20000)]
CALLS = 50


def median_ms(call: Callable[[int], object]) -> float:
    times = []
    for i in range(CALLS):
        start = time.perf_counter()
        call(i)
        times.append(time.perf_counter() - start)
    return statistics.median(times) * 1000


def measure(skus: int, days: int, root: Path) -> dict[str, float]:
    path = root / f"{skus}x{days}.db"
    start = time.perf_counter()
    store.build(synth.generate(skus, days), path).close()
    build_s = time.perf_counter() - start

    twin = Twin(path)
    ids = [s["id"] for s in twin.skus()]
    step = max(1, len(ids) // CALLS)
    pick = lambda i: ids[(i * step) % len(ids)]  # noqa: E731
    group = twin.skus()[0]["grp"]
    row = {
        "rows": skus * days,
        "build_s": build_s,
        "rows_per_s": skus * days / build_s,
        "mb": path.stat().st_size / 1e6,
        "position_ms": median_ms(lambda i: twin.position(pick(i))),
        "group_ms": median_ms(lambda i: twin.group(group)),
        "project_ms": median_ms(lambda i: twin.project(pick(i), 14, 1000.0, 7)),
        "simulate_ms": median_ms(lambda i: twin.simulate(pick(i), 14, 1000.0, 7)),
    }
    start = time.perf_counter()
    twin.append_day("2099-01-01", [Flow(sku, "2099-01-01", production=1.0, sales_order=1.0) for sku in ids])
    row["append_day_ms"] = (time.perf_counter() - start) * 1000
    twin.close()
    return row


def measure_supply(skus: int, days: int, materials: int, root: Path) -> dict[str, float]:
    path = root / f"{skus}x{days}x{materials}.db"
    start = time.perf_counter()
    store.build(synth.generate(skus, days, materials=materials), path).close()
    build_s = time.perf_counter() - start

    twin = Twin(path)
    count = lambda table: twin.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: E731
    names = [m for (m,) in twin.db.execute("SELECT id FROM material")]
    suppliers = [s for (s,) in twin.db.execute("SELECT id FROM supplier")]
    ids = [s["id"] for s in twin.skus()]
    past = twin.db.execute("SELECT date FROM day ORDER BY date LIMIT 1 OFFSET ?", (days // 2,)).fetchone()[0]
    row = {
        "rows": count("flow"),
        "orders": count("purchase_order"),
        "materials": materials,
        "build_s": build_s,
        "mb": path.stat().st_size / 1e6,
        "material_ms": median_ms(lambda i: twin.material(names[i * 97 % len(names)])),
        "supplier_ms": median_ms(lambda i: twin.supplier(suppliers[i % len(suppliers)])),
        "delay_ms": median_ms(lambda i: twin.supplier_delay(suppliers[i % len(suppliers)], 14)),
        "capital_ms": median_ms(lambda i: twin.capital()),
        "past_ms": median_ms(lambda i: twin.position(ids[i * 31 % len(ids)], past)),
    }
    # A daily update that re-reads the whole order book, as a full ERP export would deliver it.
    book = list(synth.generate(skus, days, materials=materials).upstream.orders)
    day = Flow(ids[0], "2099-01-01", production=1.0, sales_order=1.0)
    start = time.perf_counter()
    sync.update(twin.db, Canonical(flows=[day], upstream=Upstream(orders=book)))
    row["update_s"] = time.perf_counter() - start
    twin.close()
    return row


def main() -> None:
    if sys.argv[1:] == ["supply"]:
        return supply()
    header = "| flow rows | build | rows/s | size | position | group | project | simulate | append a day |"
    print(header)
    print("|" + "---|" * 9)
    with tempfile.TemporaryDirectory() as tmp:
        for skus, days in SIZES:
            r = measure(skus, days, Path(tmp))
            print(
                f"| {r['rows']:,} | {r['build_s']:.1f} s | {r['rows_per_s']:,.0f} | {r['mb']:.0f} MB | "
                f"{r['position_ms']:.2f} ms | {r['group_ms']:.1f} ms | {r['project_ms']:.1f} ms | "
                f"{r['simulate_ms']:.1f} ms | {r['append_day_ms']:.0f} ms |",
                flush=True,
            )


def supply() -> None:
    print(
        "| flow rows | purchase orders | materials | build | size | material | supplier | supplier delay "
        "| money tied up | past position | daily update |"
    )
    print("|" + "---|" * 11)
    with tempfile.TemporaryDirectory() as tmp:
        for skus, days, materials in SUPPLY_SIZES:
            r = measure_supply(skus, days, materials, Path(tmp))
            print(
                f"| {r['rows']:,} | {r['orders']:,} | {r['materials']:,} | {r['build_s']:.0f} s | {r['mb']:.0f} MB | "
                f"{r['material_ms']:.1f} ms | {r['supplier_ms']:.1f} ms | {r['delay_ms']:.0f} ms | "
                f"{r['capital_ms']:.0f} ms | {r['past_ms']:.2f} ms | {r['update_s']:.1f} s |",
                flush=True,
            )


if __name__ == "__main__":
    main()
