import json

import pytest

from mm import dashboard, paint, store, sync
from mm.twin import Twin


@pytest.fixture(scope="module")
def twin(tmp_path_factory):
    path = tmp_path_factory.mktemp("ui") / "twin.db"
    db = store.build(paint.generate(70), path)
    sync.update(db, paint.generate(100))
    db.close()
    return Twin(path)


def fetch(twin, url):
    status, kind, body = dashboard.respond(twin, url)
    return status, json.loads(body) if kind == "application/json" else body


def test_pages_are_served(twin):
    for page in ("/", "/tables"):
        status, body = fetch(twin, page)
        assert status == 200 and b"<title>Manufacturer model</title>" in body


def test_the_map_accounts_for_all_the_money(twin):
    """Every month's suppliers, materials and products line up, and the latest month sums to the live figures."""
    flows = fetch(twin, "/api/flows")[1]
    latest, live = flows["by_month"][flows["months"][-1]], twin.capital()
    assert len(latest["material_value"]) == len(flows["materials"]) == 198
    assert sum(latest["material_value"]) == pytest.approx(live["materials_on_hand"], rel=1e-3)
    assert sum(latest["product_value"]) == pytest.approx(live["finished_goods"], rel=1e-3)
    assert sum(latest["on_order"]) == pytest.approx(live["open_purchase_orders"], rel=1e-3)
    assert all(0 <= s < len(flows["suppliers"]) for s in latest["material_supplier"])
    assert all(p < len(flows["products"]) and m < len(flows["materials"]) for p, m, _ in flows["recipe"])


def test_overview_agrees_with_the_twin(twin):
    status, overview = fetch(twin, "/api/overview")
    assert status == 200
    assert overview["through"] == twin.meta("as_of")
    assert overview["capital"] == twin.capital()
    assert overview["product_count"] == 25 and len(overview["suppliers"]) == paint.SUPPLIERS
    assert [m["month"] for m in overview["months"]] == ["2023-01", "2023-02", "2023-03", "2023-04"]
    assert overview["changes"]["events"][-1]["kind"] == "update"


def test_detail_endpoints(twin):
    (supplier,) = twin.db.execute("SELECT id FROM supplier LIMIT 1").fetchone()
    then = fetch(twin, "/api/product?id=Retail_0001&on=2023-02-01")[1]
    assert then["position"] == twin.position("Retail_0001", "2023-02-01")
    late = fetch(twin, f"/api/supplier?id={supplier}&delay=14")[1]
    assert late["delay"] == twin.supplier_delay(supplier, 14)
    assert fetch(twin, f"/api/supplier?id={supplier}")[1]["delay"] is None
    assert fetch(twin, "/api/material?id=Part_0001")[1]["material"] == twin.material("Part_0001")
    assert fetch(twin, "/api/allocation?month=2023-02")[1]["month"] == "2023-02"


def test_bad_requests_are_reported(twin):
    assert fetch(twin, "/api/product?id=nope")[0] == 400
    assert fetch(twin, "/api/product")[0] == 400
    assert fetch(twin, "/api/allocation?month=1999-01")[0] == 400
    assert fetch(twin, "/api/nothing")[0] == 404


def test_a_twin_without_supply_data_has_an_overview(toy):
    overview = fetch(toy, "/api/overview")[1]
    assert overview["capital"] is None and overview["suppliers"] == []
    assert overview["months"][0]["materials_on_hand"] == 0
