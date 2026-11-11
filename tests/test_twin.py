import pytest

from mm.twin import Twin


def test_opening_balance_is_the_smallest_that_stays_non_negative(toy):
    # Y's storage runs 10 ahead for 20 days (+200), then drains 10 a day for 10 days: never negative.
    assert toy.assumption("opening_storage_stock:Y") == 0
    assert toy.assumption("opening_factory_stock:X") == 0
    assert toy.assumption("opening_backlog:X") == 0


def test_position_follows_the_flows(toy):
    x = toy.position("X")
    assert x["storage_stock_units"] == 300
    assert x["available_units"] == 300
    assert x["avg_daily_demand_units"] == 90
    assert x["days_of_cover"] == pytest.approx(300 / 90, abs=0.05)


def test_group_capacity_and_load(toy):
    g = toy.group("G")
    # Days 1-20 the group makes 12 t/day, so the best rolling week is 12.
    assert g["capacity_tons_per_day"] == 12
    # Trailing 28 days: X 10 t/day, Y 20 units on 18 of 28 days.
    assert g["avg_load_tons_per_day"] == pytest.approx(10 + 0.1 * 20 * 18 / 28, abs=0.01)
    assert [s["sku"] for s in g["skus_by_days_of_cover"]] == ["X", "Y"]


def test_plain_projection_is_linear(toy):
    p = toy.project("X", 5)
    assert p["daily_available_units"] == [310, 320, 330, 340, 350]
    assert p["first_shortfall_day"] is None
    assert "feasible_without_shortfall" not in p


def test_extra_order_within_stock_is_feasible(toy):
    p = toy.project("X", 14, extra_qty=300, due_in_days=3)
    assert p["feasible_without_shortfall"]


def test_extra_order_beyond_headroom_reports_the_shortfall_day(toy):
    limit = toy.project("X", 14, extra_qty=1, due_in_days=3)["max_feasible_extra_units"]
    p = toy.project("X", 14, extra_qty=limit + 50, due_in_days=3)
    assert not p["feasible_without_shortfall"]
    assert p["first_shortfall_day"] == 3


@pytest.mark.parametrize("due", [1, 4, 9, 14])
def test_max_feasible_is_the_feasibility_boundary(toy, due):
    limit = toy.project("X", 14, extra_qty=1, due_in_days=due)["max_feasible_extra_units"]
    assert toy.project("X", 14, extra_qty=limit - 1, due_in_days=due)["feasible_without_shortfall"]
    assert not toy.project("X", 14, extra_qty=limit + 1, due_in_days=due)["feasible_without_shortfall"]


def test_downtime_removes_production_and_spare_capacity(toy):
    before = toy.project("X", 14, extra_qty=1, due_in_days=7)
    toy.record("downtime", {"group": "G", "from_day": 1, "to_day": 6}, actor="maintenance")
    after = toy.project("X", 14, extra_qty=1, due_in_days=7)
    assert after["daily_available_units"][5] == pytest.approx(before["daily_available_units"][5] - 6 * 100, abs=1)
    assert after["max_feasible_extra_units"] < before["max_feasible_extra_units"]


def test_accepted_orders_persist_across_connections(toy, tmp_path):
    toy.record("accept_order", {"sku": "X", "qty": 120, "due_in_days": 5}, actor="planner")
    reopened = Twin(tmp_path / "twin.db")
    assert reopened.position("X")["open_backlog_units"] == 120
    assert reopened.position("X")["available_units"] == 180
    assert reopened.events()[0]["actor"] == "planner"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"horizon_days": 0},
        {"horizon_days": 7, "extra_qty": 10, "due_in_days": 10},
        {"horizon_days": 7, "extra_qty": -1},
    ],
)
def test_project_rejects_bad_arguments(toy, kwargs):
    with pytest.raises(ValueError):
        toy.project("X", **kwargs)


def test_unknown_names_raise(toy):
    with pytest.raises(KeyError):
        toy.position("nope")
    with pytest.raises(KeyError):
        toy.group("nope")
    with pytest.raises(ValueError):
        toy.record("refund", {}, actor="x")
