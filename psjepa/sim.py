"""A simulated supply side whose suppliers each work through a queue of orders that no record shows."""

from __future__ import annotations

import random
from bisect import bisect_right

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.schema import MANUFACTURER

Truth = list[tuple[float, str, int]]  # time, supplier, orders it has yet to finish


def supplier_queue(
    suppliers: int = 4, materials: int = 10, products: int = 6, days: int = 365, seed: int = 0
) -> tuple[Graph, list[Event], Truth]:
    """Orders arrive at random and each supplier finishes one at a time, slowing for one stretch of the year."""
    rng, graph = random.Random(seed), Graph(MANUFACTURER)
    names = [f"SUP-{n:02d}" for n in range(suppliers)]
    for name in names:
        graph.add(name, "supplier")
    supplies = {}
    for n in range(materials):
        material = graph.add(f"MAT-{n:03d}", "material")
        supplies[material] = names[n % suppliers]
        graph.link(supplies[material], material)
    for n in range(products):
        product = graph.add(f"SKU-{n:03d}", "product")
        for material in rng.sample(list(supplies), k=min(3, materials)):
            graph.link(material, product)

    per_day = {name: sum(s == name for s in supplies.values()) / 5 for name in names}
    slow = {name: rng.uniform(0, days * 0.7) for name in names}
    free = dict.fromkeys(names, 0.0)
    placed, finished = {name: [] for name in names}, {name: [] for name in names}
    events, time, count = [], 0.0, 0
    while True:
        time += rng.expovariate(materials / 5)
        if time >= days:
            break
        material = rng.choice(list(supplies))
        supplier, order = supplies[material], graph.add(f"PO-{count:05d}", "purchase_order")
        count += 1
        lead = rng.choice((7.0, 10.0, 14.0))
        rate = per_day[supplier] * (0.6 if slow[supplier] <= time < slow[supplier] + days * 0.2 else 1.4)
        done = max(time, free[supplier]) + rng.expovariate(rate)
        free[supplier] = done
        placed[supplier].append(time)
        finished[supplier].append(done)
        arrives, parties = done + rng.uniform(2, 5), (order, supplier, material)
        steps = [(time, "place", (rng.uniform(0.5, 2), lead / 10)), (time + rng.uniform(0.2, 1), "confirm", ())]
        steps += [(done, "ship", ()), (arrives, "receive", (arrives - time - lead,))]
        if arrives > time + lead:
            steps.append((time + lead, "overdue", ()))
        events += [Event(at, "purchasing", kind, parties, values) for at, kind, values in steps if at < days]

    events.sort(key=lambda event: event.time)
    for done in finished.values():
        done.sort()
    truth = [
        (
            e.time,
            e.entities[1],
            bisect_right(placed[e.entities[1]], e.time) - bisect_right(finished[e.entities[1]], e.time),
        )
        for e in events
    ]
    return graph, events, truth
