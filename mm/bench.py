"""Build synthetic twins of increasing size and time the operations an agent calls.

python -m mm.bench
"""

import statistics
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from mm import store, synth
from mm.ingest_supplygraph import Flow
from mm.twin import Twin

SIZES = [(40, 221), (500, 1095), (2000, 1095), (5000, 1460)]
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


def main() -> None:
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


if __name__ == "__main__":
    main()
