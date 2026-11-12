import pytest

from mm import paint, store, sync
from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream
from mm.twin import Twin

from .conftest import day
from .test_upstream import plant  # noqa: F401


def supply(**changes):
    """The `plant` fixture's supply data, with some of it changed."""
    base = {
        "suppliers": [Supplier("S1", "Pigments"), Supplier("S2", "Packaging")],
        "materials": [Material("M1", "S1", 3.0, 15, 7000), Material("M2", "S2", 0.5, 5, 100_000)],
        "bom": [Requirement("X", "M1", 2), Requirement("Y", "M2", 1)],
    }
    return Canonical(upstream=Upstream(**(base | changes)))


def february(n, **flows):
    return f"2024-02-{n:02d}", flows


def test_a_past_day_can_be_read_back(toy):
    """X builds 10 units a day from nothing, so it held 150 at the end of day 15."""
    then = toy.position("X", day(15))
    assert (then["as_of"], then["available_units"], then["avg_daily_demand_units"]) == (day(15), 150, 90)
    assert toy.position("X", day(30)) == toy.position("X")
    with pytest.raises(ValueError):
        toy.position("X", "2023-12-31")


def test_a_past_day_uses_the_rates_of_its_own_time(toy):
    """Y stopped production after day 20; on day 20 its trailing rate was still 20 a day."""
    assert toy.position("Y", day(20))["avg_daily_production_units"] == 20
    assert toy.position("Y")["avg_daily_production_units"] < 20


def test_months_are_summarised(plant):  # noqa: F811
    (january,) = plant.history("product", "X")["months"]
    assert january == {
        "month": "2024-01",
        "production": 3000,
        "demand": 2700,
        "delivered": 2700,
        "stock_end_units": 300,
        "available_end_units": 300,
        "lowest_available_units": 10,
        "unit_value": 10,
    }
    (material,) = plant.history("material", "M1")["months"]
    assert (material["received"], material["used"], material["on_hand_end_units"]) == (1000, 6000, 2000)
    (supplier,) = plant.history("supplier", "S1")["months"]
    assert (supplier["orders_received"], supplier["orders_late"], supplier["avg_days_late_when_late"]) == (1, 1, 3)
    assert supplier["open_order_value"] == 9000


def test_the_latest_month_agrees_with_the_live_figures(tmp_path):
    """Monthly summaries and live balances are computed separately; they must meet at today."""
    store.build(paint.generate(100), tmp_path / "twin.db").close()
    twin = Twin(tmp_path / "twin.db")
    latest, live = twin.history("company")["months"][-1], twin.capital()
    for key in ("materials_on_hand", "finished_goods", "open_purchase_orders"):
        assert latest[key] == pytest.approx(live[key], abs=0.02)
    by_supplier = twin.allocation()["by_supplier"]
    assert sum(s["materials_on_hand"] for s in by_supplier) == pytest.approx(live["materials_on_hand"], abs=1)


def test_a_changed_cost_keeps_the_old_value_with_its_dates(plant):  # noqa: F811
    summary = sync.update(plant.db, supply(materials=[Material("M1", "S1", 4.5, 15, 7000)]))
    assert summary["supply_changes"] == 1
    assert plant.material("M1")["unit_cost"] == 4.5
    (change,) = plant.history("material", "M1")["changes"]
    assert (change["field"], change["was"], change["from"], change["until"]) == ("unit_cost", 3.0, day(1), day(30))
    assert plant.changes(day(30))["facts"] == [change]
    assert plant.changes("2024-02-01")["facts"] == []


def test_two_changes_give_two_periods(plant):  # noqa: F811
    sync.update(plant.db, supply(materials=[Material("M1", "S1", 4.5, 15, 7000)]))
    plant.append_day("2024-01-31", [])
    sync.update(plant.db, supply(materials=[Material("M1", "S1", 5.0, 15, 7000)]))
    spans = [(c["was"], c["from"], c["until"]) for c in plant.history("material", "M1")["changes"]]
    assert spans == [(3.0, day(1), day(30)), (4.5, day(31), day(31))]


def test_a_supplier_switch_leaves_open_orders_with_the_old_supplier(plant):  # noqa: F811
    sync.update(plant.db, supply(materials=[Material("M1", "S2", 3.0, 15, 7000)]))
    assert plant.material("M1")["supplier"] == "S2"
    assert plant.supplier("S1")["open_orders"] == 1 and plant.supplier("S1")["materials"] == []
    assert [c["id"] for c in plant.history("supplier", "S1")["changes"]] == ["M1"]
    # S1's open order still slips 14 days, but new orders now come from S2 on day 16: five days lost, not eight.
    late = plant.supplier_delay("S1", 14)["products_affected"]
    assert [(p["sku"], p["output_lost_units"]) for p in late] == [("X", 500.0)]


def test_a_recipe_change_does_not_rewrite_past_use(plant):  # noqa: F811
    """M1 has 2,000 on hand after 3,000 X at two each. From now on X takes three."""
    sync.update(plant.db, supply(bom=[Requirement("X", "M1", 3)]))
    assert plant.material("M1")["on_hand_units"] == 2000
    plant.append_day("2024-01-31", [Flow("X", "2024-01-31", production=100)])
    assert plant.material("M1")["on_hand_units"] == 1700
    january = plant.history("material", "M1")["months"][0]
    assert (january["used"], january["on_hand_end_units"]) == (6300, 1700)
    (change,) = plant.history("product", "X")["changes"]
    assert (change["kind"], change["id"], change["was"]) == ("requirement", "X|M1", 2.0)


def test_a_shortage_is_recorded_as_a_spell(plant):  # noqa: F811
    """M1 runs at 200 a day with 2,000 on hand and nothing arriving: under a day's use from 9 February."""
    for n in range(31, 32):
        plant.append_day(f"2024-01-{n}", [Flow("X", f"2024-01-{n}", production=100)])
    for n in range(1, 13):
        date = f"2024-02-{n:02d}"
        plant.append_day(date, [Flow("X", date, production=100 if n <= 9 else 0)])
    (spell,) = plant.history("material", "M1")["shortages"]
    assert spell == {"material": "M1", "first": "2024-02-09", "last": "2024-02-12", "supplier": "S1", "days": 4}
    assert plant.history("supplier", "S1")["shortages"] == [spell]
    assert plant.history("material", "M1")["months"][-1]["low_days"] == 4


def test_an_accepted_order_counts_until_it_is_closed(toy):
    order = toy.record("accept_order", {"sku": "X", "qty": 120, "due_in_days": 5}, "ana")["event_id"]
    assert toy.position("X")["open_backlog_units"] == 120
    toy.append_day("2024-01-31", [])
    toy.record("close_order", {"order": order, "outcome": "booked"}, "ana")
    assert toy.position("X")["open_backlog_units"] == 0
    assert toy.position("X", day(30))["open_backlog_units"] == 120
    assert toy.position("X", day(29))["open_backlog_units"] == 0
    with pytest.raises(ValueError):
        toy.record("close_order", {"order": order, "outcome": "booked"}, "ana")
    with pytest.raises(KeyError):
        toy.record("close_order", {"order": 999, "outcome": "cancelled"}, "ana")


def test_unknown_history_is_rejected(toy):
    with pytest.raises(KeyError):
        toy.history("product", "nope")
    with pytest.raises(ValueError):
        toy.history("warehouse", "X")
    with pytest.raises(KeyError):
        toy.allocation("1999-01")


def test_orders_placed_in_history_keep_their_supplier(plant):  # noqa: F811
    plant.place_order("PO9", "M1", 10, "2024-02-20")
    sync.update(plant.db, supply(materials=[Material("M1", "S2", 3.0, 15, 7000)]))
    plant.place_order("PO10", "M1", 10, "2024-02-21")
    placed = dict(plant.db.execute("SELECT reference, supplier FROM purchase_order WHERE reference IN ('PO9', 'PO10')"))
    assert placed == {"PO9": "S1", "PO10": "S2"}
    assert PurchaseOrder("PO9", "M1", day(30), "2024-02-20", 10).received is None
