import pytest

from mm import store, synth
from mm.ingest_supplygraph import Canonical, Flow
from mm.twin import Twin

SKUS, DAYS, HELD_BACK = 12, 90, 30


def assert_close(got, want):
    """Equal up to the last rounded digit: the two builds add the same floats in a different order."""
    if isinstance(want, dict):
        assert got.keys() == want.keys()
        for key in want:
            assert_close(got[key], want[key])
    elif isinstance(want, list | tuple):
        assert len(got) == len(want)
        for g, w in zip(got, want, strict=True):
            assert_close(g, w)
    elif isinstance(want, float):
        assert got == pytest.approx(want, abs=0.11)
    else:
        assert got == want


def snapshot(twin):
    skus = [s["id"] for s in twin.skus()]
    groups = sorted({s["grp"] for s in twin.skus()})
    return (
        [twin.position(s) for s in skus],
        [twin.group(g) for g in groups],
        [twin.project(s, 14, 500.0, 7) for s in skus],
        [twin.simulate(s, 14, 500.0, 7, paths=100) for s in skus],
    )


def test_appending_days_matches_building_from_the_full_history(tmp_path):
    data = synth.generate(SKUS, DAYS)
    flows = list(data.flows)
    dates = sorted({f.date for f in flows})
    cut = dates[-HELD_BACK]

    store.build(Canonical(skus=data.skus, flows=flows), tmp_path / "full.db").close()
    early = [f for f in flows if f.date < cut]
    store.build(Canonical(skus=data.skus, flows=early), tmp_path / "grown.db").close()
    grown = Twin(tmp_path / "grown.db")
    for date in dates[-HELD_BACK:]:
        grown.append_day(date, [f for f in flows if f.date == date])

    assert_close(snapshot(grown), snapshot(Twin(tmp_path / "full.db")))


def test_synthetic_stock_never_goes_negative(tmp_path):
    store.build(synth.generate(SKUS, DAYS), tmp_path / "twin.db").close()
    twin = Twin(tmp_path / "twin.db")
    for sku in twin.skus():
        assert twin.assumption(f"opening_factory_stock:{sku['id']}") == 0


def test_a_missing_sku_is_recorded_as_an_idle_day(toy):
    before = toy.position("Y")
    toy.append_day(
        "2024-01-31", [Flow("X", "2024-01-31", production=100, factory_issue=100, delivery=90, sales_order=90)]
    )
    after = toy.position("Y")
    assert after["as_of"] == "2024-01-31"
    assert after["available_units"] == before["available_units"]
    assert after["avg_daily_production_units"] < before["avg_daily_production_units"]


@pytest.mark.parametrize(
    "date,flows,error",
    [
        ("2024-01-30", [], ValueError),
        ("2024-02-01", [Flow("Z", "2024-02-01")], KeyError),
        ("2024-02-01", [Flow("X", "2024-02-02")], ValueError),
    ],
)
def test_append_rejects_bad_input(toy, date, flows, error):
    with pytest.raises(error):
        toy.append_day(date, flows)
    assert toy.meta("as_of") == "2024-01-30"
