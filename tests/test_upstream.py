import pytest

from mm import paint, store, twin, upstream
from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream

from .conftest import day


@pytest.fixture
def plant(tmp_path):
    """The toy company with materials. As of 2024-01-30:

    X has made 3,000 units at 100 a day against demand of 90, so 300 are available. Each X takes
    two units of M1: 7,000 opening + 1,000 received - 6,000 used leaves 2,000, ten days of use.
    One order of 3,000 from supplier S1 is promised for day 5, and M1's lead time is 15 days.
    Y takes one unit of M2 from supplier S2, which has plenty.
    """
    skus = [
        {"id": sku, "source_column": sku, "group": "G", "subgroup": "G1", "ton_per_unit": 0.1} for sku in ("X", "Y")
    ]
    flows = []
    for n in range(1, 31):
        flows.append(Flow("X", day(n), production=100, factory_issue=100, delivery=90, sales_order=90))
        flows.append(Flow("Y", day(n), production=20, factory_issue=20, delivery=10, sales_order=10))
    supply = Upstream(
        suppliers=[Supplier("S1", "Pigments"), Supplier("S2", "Packaging")],
        materials=[Material("M1", "S1", 3.0, 15, 7000), Material("M2", "S2", 0.5, 5, 100_000)],
        bom=[Requirement("X", "M1", 2), Requirement("Y", "M2", 1)],
        orders=[
            PurchaseOrder("PO1", "M1", day(2), day(10), 1000, received=day(13)),
            PurchaseOrder("PO2", "M1", day(20), "2024-02-04", 3000),
        ],
        conversion_cost={"X": 4.0, "Y": 1.0},
    )
    path = tmp_path / "twin.db"
    store.build(Canonical(skus=skus, flows=flows, upstream=supply), path).close()
    return twin.Twin(path)


def test_material_stock_is_opening_plus_receipts_minus_use(plant):
    m1 = plant.material("M1")
    assert m1["on_hand_units"] == 2000
    assert m1["planned_daily_use_units"] == 200
    assert m1["days_of_cover"] == 10
    assert m1["stock_value"] == 6000
    assert m1["used_by"] == ["X"]
    assert [(o["units"], o["days_overdue"]) for o in m1["open_orders"]] == [(3000, 0)]


def test_supplier_record_counts_late_deliveries(plant):
    s1 = plant.supplier("S1")
    assert (s1["orders_received"], s1["share_late"], s1["avg_days_late_when_late"]) == (1, 1.0, 3.0)
    assert (s1["open_orders"], s1["overdue_orders"]) == (1, 0)
    assert plant.supplier("S2")["share_late"] is None


def test_production_draws_down_materials(plant):
    plant.append_day("2024-01-31", [Flow("X", "2024-01-31", production=50)])
    assert plant.material("M1")["on_hand_units"] == 1900


def test_receiving_an_order_adds_stock_and_updates_the_record(plant):
    plant.receive("PO2", "2024-02-06")
    assert plant.material("M1")["on_hand_units"] == 5000
    assert plant.material("M1")["open_orders"] == []
    assert plant.supplier("S1")["orders_received"] == 2
    assert plant.supplier("S1")["avg_days_late_when_late"] == 2.5
    with pytest.raises(ValueError):
        plant.receive("PO2", "2024-02-07")


def test_placing_an_order(plant):
    plant.place_order("PO3", "M2", 500, "2024-02-05")
    assert [o["order"] for o in plant.material("M2")["open_orders"]] == ["PO3"]
    with pytest.raises(KeyError):
        plant.place_order("PO4", "nope", 1, "2024-02-05")
    with pytest.raises(ValueError):
        plant.place_order("PO3", "M2", 1, "2024-02-05")


def test_no_delay_changes_nothing(plant):
    result = plant.supplier_delay("S1", 0)
    assert result["materials_running_out"] == [] and result["products_affected"] == []


def test_a_ten_day_delay_stops_output_but_stock_absorbs_it(plant):
    """Stock lasts through day 10 and the order lands on day 15: four days of X are lost."""
    result = plant.supplier_delay("S1", 10)
    assert result["materials_running_out"] == [{"material": "M1", "runs_out_day": 11, "without_delay": None}]
    assert result["products_affected"] == [
        {"sku": "X", "output_lost_units": 400.0, "first_shortfall_day": None, "without_delay": None}
    ]


def test_a_fourteen_day_delay_runs_the_product_short(plant):
    """Eight days are lost. X has 400 available after day 10 and ships 90 a day: short on day 15."""
    (x,) = plant.supplier_delay("S1", 14)["products_affected"]
    assert x == {"sku": "X", "output_lost_units": 800.0, "first_shortfall_day": 15, "without_delay": None}


def test_a_delay_at_another_supplier_does_not_touch_the_product(plant):
    assert plant.supplier_delay("S2", 30)["products_affected"] == []


def test_capital(plant):
    """X is worth 2 x 3.0 + 4.0 = 10 a unit and Y 0.5 + 1.0 = 1.5; 300 X and 300 Y are in stock."""
    assert plant.capital() == {
        "as_of": "2024-01-30",
        "materials_on_hand": 2000 * 3.0 + (100_000 - 600) * 0.5,
        "finished_goods": 300 * 10 + 300 * 1.5,
        "open_purchase_orders": 9000.0,
    }


def test_unknown_names_are_rejected(plant):
    for call in (plant.material, plant.supplier):
        with pytest.raises(KeyError):
            call("nope")
    with pytest.raises(KeyError):
        plant.supplier_delay("nope", 5)
    with pytest.raises(ValueError):
        plant.supplier_delay("S1", -1)


def test_a_twin_without_supply_data_still_builds(toy):
    assert toy.capital()["materials_on_hand"] == 0


@pytest.fixture(scope="module")
def paints(tmp_path_factory):
    path = tmp_path_factory.mktemp("paint") / "twin.db"
    canonical = paint.generate(days=150, seed=1)
    store.build(canonical, path).close()
    return canonical, twin.Twin(path)


def test_paint_network_matches_the_source(paints):
    canonical, _ = paints
    assert len(canonical.skus) == 25
    assert len(canonical.upstream.materials) == 198
    assert len(canonical.upstream.suppliers) == paint.SUPPLIERS
    assert all(qty >= 1 for _, _, qty in canonical.upstream.bom)


def test_paint_history_never_uses_material_it_does_not_have(paints):
    _, model = paints
    assert min(m["on_hand"] for m in upstream.stock(model.db)) >= -1e-6


def test_paint_orders_are_promised_at_the_listed_lead_time(paints):
    _, model = paints
    gaps = model.db.execute(
        "SELECT DISTINCT julianday(p.promised) - julianday(p.ordered) - m.lead_days "
        "FROM purchase_order p JOIN material m ON m.id = p.material"
    ).fetchall()
    assert [tuple(gap) for gap in gaps] == [(0.0,)]


def test_every_paint_supplier_can_be_delayed(paints):
    _, model = paints
    for (supplier,) in model.db.execute("SELECT id FROM supplier"):
        result = model.supplier_delay(supplier, 21, horizon_days=45)
        assert all(p["output_lost_units"] > 0 for p in result["products_affected"])


def test_supply_tools_answer_through_the_tool_interface(paints):
    from mm.tools import Workbench, run_tool

    _, model = paints
    path = model.db.execute("PRAGMA database_list").fetchone()["file"]
    arm = Workbench(path, "tester")
    (supplier,) = model.db.execute("SELECT id FROM supplier LIMIT 1").fetchone()
    for name, args in [
        ("get_capital", {}),
        ("get_supplier", {"supplier": supplier}),
        ("supplier_delay", {"supplier": supplier, "delay_days": 14, "horizon_days": 30}),
        ("get_overview", {}),
    ]:
        _, failed = run_tool(arm, name, args)
        assert not failed, name
    assert run_tool(arm, "get_material", {"material": "nope"})[1]


def test_search_treats_wildcards_literally(paints):
    _, model = paints
    assert model.search("Retail_0007") == {"products": [{"sku": "Retail_0007", "group": "paint", "subgroup": "paint"}]}
    assert model.search("%") == {}
    assert model.search("Retail%0007") == {}


def test_supplier_material_use_matches_one_at_a_time(paints):
    """`supplier` computes every material's use in one query; it must agree with asking for each."""
    _, model = paints
    (supplier,) = model.db.execute("SELECT supplier FROM material GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1").fetchone()
    for listed in model.supplier(supplier)["materials"]:
        alone = model.material(listed["material"])
        assert (listed["planned_daily_use_units"], listed["used_by"]) == (
            alone["planned_daily_use_units"],
            alone["used_by"],
        )


def test_synthetic_supply_builds_and_answers(tmp_path):
    """The load-test generator's supply side is consistent enough for every supply question."""
    from mm import synth

    data = synth.generate(30, 90, materials=120)
    store.build(data, tmp_path / "twin.db").close()
    model = twin.Twin(tmp_path / "twin.db")
    (supplier,) = model.db.execute("SELECT id FROM supplier LIMIT 1").fetchone()
    assert model.db.execute("SELECT COUNT(*) FROM material").fetchone()[0] == 120
    assert model.supplier(supplier)["materials"]
    assert model.supplier_delay(supplier, 20, horizon_days=30)["supplier"] == supplier
    assert model.capital()["open_purchase_orders"] > 0
