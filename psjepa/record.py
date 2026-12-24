"""The event history of a twin built by `mm`: its purchase orders, replayed in the order they happened."""

from __future__ import annotations

import math
import sqlite3
from datetime import date
from pathlib import Path

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.schema import MANUFACTURER

ORDERS = "SELECT reference, material, supplier, ordered, promised, qty, received FROM purchase_order ORDER BY ordered"


def history(twin: str | Path) -> tuple[Graph, list[Event]]:
    db = sqlite3.connect(f"file:{twin}?mode=ro", uri=True)
    graph = Graph(MANUFACTURER)
    for (supplier,) in db.execute("SELECT id FROM supplier"):
        graph.add(f"supplier/{supplier}", "supplier")
    for material, supplier in db.execute("SELECT id, supplier FROM material"):
        graph.add(f"material/{material}", "material")
        graph.link(f"supplier/{supplier}", f"material/{material}")
    for sku, material in db.execute("SELECT sku, material FROM bom"):
        graph.add(f"product/{sku}", "product")
        graph.link(f"material/{material}", f"product/{sku}")

    orders = db.execute(ORDERS).fetchall()
    db.close()
    if not orders:
        return graph, []
    start = date.fromisoformat(orders[0][3])
    last = max(day for order in orders for day in (order[3], order[6]) if day)

    def days(day: str) -> float:
        return float((date.fromisoformat(day) - start).days)

    events = []
    for reference, material, supplier, ordered, promised, qty, received in orders:
        order = graph.add(f"purchase_order/{reference}", "purchase_order")
        parties = (order, f"supplier/{supplier}", f"material/{material}")
        events.append(
            Event(days(ordered), "purchasing", "place", parties, (math.log1p(qty), days(promised) - days(ordered)))
        )
        if (received or last) > promised:
            events.append(Event(days(promised), "purchasing", "overdue", parties))
        if received:
            events.append(Event(days(received), "purchasing", "receive", parties, (days(received) - days(promised),)))
    events.sort(key=lambda event: event.time)
    return graph, events
