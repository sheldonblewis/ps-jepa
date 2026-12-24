from mm import store
from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream
from psjepa.record import history


def test_a_twins_orders_become_events_in_order(tmp_path):
    upstream = Upstream(
        suppliers=[Supplier("S")],
        materials=[Material("M", "S", unit_cost=1.0, lead_days=5, opening_stock=0)],
        bom=[Requirement("X", "M", 1.0)],
        orders=[
            PurchaseOrder("A", "M", "2024-01-01", "2024-01-06", 10, "2024-01-09"),
            PurchaseOrder("B", "M", "2024-01-03", "2024-01-08", 10, "2024-01-07"),
            PurchaseOrder("C", "M", "2024-01-04", "2024-01-20", 10),
        ],
    )
    skus = [{"id": "X", "source_column": "X", "group": "G", "subgroup": "G1", "ton_per_unit": 0.1}]
    path = tmp_path / "twin.db"
    store.build(Canonical(skus=skus, flows=[Flow("X", "2024-01-01", production=1)], upstream=upstream), path).close()

    graph, events = history(path)
    assert graph.out[graph.index["supplier/S"]] == [graph.index["material/M"]]
    assert graph.out[graph.index["material/M"]] == [graph.index["product/X"]]
    assert [(e.time, e.kind, e.entities[0][-1]) for e in events] == [
        (0, "place", "A"), (2, "place", "B"), (3, "place", "C"),
        (5, "overdue", "A"), (6, "receive", "B"), (8, "receive", "A"),
    ]  # fmt: skip
    assert events[-1].values == (3,)
