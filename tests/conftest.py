import pytest

from mm import build, ingest_supplygraph, twin
from mm.ingest_supplygraph import Canonical


def flow(sku, day, production=0.0, factory_issue=0.0, delivery=0.0, sales_order=0.0):
    return {
        "sku": sku,
        "date": f"2024-01-{day:02d}",
        "production": production,
        "factory_issue": factory_issue,
        "delivery": delivery,
        "sales_order": sales_order,
    }


@pytest.fixture
def toy(tmp_path):
    """One group, two SKUs, 30 days of steady flows that can be checked by hand.

    X makes 100/day (10 t/day) and ships 90, so stock builds by 10 a day.
    Y makes 20/day (2 t/day) in the first 20 days only, and ships 10 throughout.
    """
    skus = [
        {"id": "X", "source_column": "X", "group": "G", "subgroup": "G1", "ton_per_unit": 0.1},
        {"id": "Y", "source_column": "Y", "group": "G", "subgroup": "G1", "ton_per_unit": 0.1},
    ]
    flows = []
    for day in range(1, 31):
        flows.append(flow("X", day, production=100, factory_issue=100, delivery=90, sales_order=90))
        made = 20 if day <= 20 else 0
        flows.append(flow("Y", day, production=made, factory_issue=made, delivery=10, sales_order=10))
    path = tmp_path / "twin.db"
    twin.build(Canonical(skus=skus, flows=flows), path).close()
    return twin.Twin(path)


@pytest.fixture(scope="session")
def real(tmp_path_factory):
    """The twin and the raw database built from the SupplyGraph files in the repo."""
    root = tmp_path_factory.mktemp("build")
    twin.build(ingest_supplygraph.load(), root / "twin.db").close()
    build.build_raw(root / "raw.db").close()
    return root
