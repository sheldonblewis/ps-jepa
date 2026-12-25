"""A simulated supply side. Each supplier also serves customers we never see, so its backlog is hidden."""

from __future__ import annotations

import random
from bisect import bisect_right
from dataclasses import dataclass, field

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.schema import MANUFACTURER

SURGE = 45.0  # days a supplier's other customers stay busy


@dataclass
class Truth:
    """What the simulation knows and the event stream does not show."""

    arrived: dict[str, list[float]] = field(default_factory=dict)
    finished: dict[str, list[float]] = field(default_factory=dict)
    late: dict[str, bool] = field(default_factory=dict)

    def backlog(self, supplier: str, time: float) -> int:
        """Jobs the supplier has taken and not finished, ours and everyone else's."""
        return bisect_right(self.arrived[supplier], time) - bisect_right(self.finished[supplier], time)


def supplier_queue(
    suppliers: int = 4, materials: int = 10, products: int = 6, days: int = 730, seed: int = 0
) -> tuple[Graph, list[Event], Truth]:
    """Each supplier finishes one job at a time, in the order they came, and now and then is swamped by others' jobs."""
    rng, graph = random.Random(seed), Graph(MANUFACTURER)
    names = [graph.add(f"SUP-{n:02d}", "supplier") for n in range(suppliers)]
    supplies = {}
    for n in range(materials):
        material = graph.add(f"MAT-{n:03d}", "material")
        supplies[material] = names[n % suppliers]
        graph.link(supplies[material], material)
    for n in range(products):
        product = graph.add(f"SKU-{n:03d}", "product")
        for material in rng.sample(list(supplies), k=min(3, materials)):
            graph.link(material, product)

    ours, time = [], rng.expovariate(materials / 5)
    while time < days:
        ours.append((time, rng.choice(list(supplies))))
        time += rng.expovariate(materials / 5)

    events, truth = [], Truth()
    for name in names:
        jobs = [(at, material) for at, material in ours if supplies[material] == name]
        surges, time = [rng.uniform(0, days) for _ in range(max(1, days // 240))], 0.0
        while time < days:
            jobs.append((time, None))
            time += rng.expovariate(2.6 if any(0 <= time - start < SURGE for start in surges) else 1.0)
        jobs.sort(key=lambda job: job[0])

        free, arrived, finished = 0.0, [], []
        for at, material in jobs:
            free = max(at, free) + rng.expovariate(2.2)
            arrived.append(at)
            finished.append(free)
            if material is None:
                continue
            order = graph.add(f"PO-{len(truth.late):05d}", "purchase_order")
            lead, arrives, parties = rng.choice((7.0, 10.0, 14.0)), free + rng.uniform(2, 5), (order, name, material)
            truth.late[order] = arrives > at + lead
            steps = [(at, "place", (rng.uniform(0.5, 2), lead / 10)), (at + rng.uniform(0.2, 1), "confirm", ())]
            steps += [(free, "ship", ()), (arrives, "receive", (arrives - at - lead,))]
            if truth.late[order]:
                steps.append((at + lead, "overdue", ()))
            events += [Event(when, "purchasing", kind, parties, values) for when, kind, values in steps if when < days]
        truth.arrived[name], truth.finished[name] = arrived, finished

    events.sort(key=lambda event: event.time)
    return graph, events, truth
