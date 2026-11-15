import pytest

from mm import paint, store, sync
from mm.records import Canonical, Flow
from mm.twin import Twin

from .conftest import day
from .test_store import assert_close
from .test_sync import contents

DAYS = 100
FIXED = {"2023-02-10", "2023-02-11", "2023-03-28"}


def corrected(flows):
    """The same history with three days revised: more output for some products, one row zeroed."""
    out = []
    for f in flows:
        if f.date in FIXED and f.sku.endswith(("3", "7")):
            f = f._replace(production=f.production * 1.5 + 7, sales_order=f.sales_order + 11)
        if f.date == "2023-03-28" and f.sku == "Retail_0001":
            f = f._replace(production=0, factory_issue=0, delivery=0, sales_order=0)
        out.append(f)
    return out


def test_restating_equals_building_from_the_corrected_source(tmp_path):
    original = paint.generate(DAYS)
    flows = list(original.flows)
    fixed = corrected(flows)
    store.build(Canonical(**{**vars(original), "flows": fixed}), tmp_path / "direct.db").close()

    store.build(Canonical(**{**vars(paint.generate(DAYS)), "flows": flows}), tmp_path / "restated.db").close()
    twin = Twin(tmp_path / "restated.db")
    summary = sync.restate(twin.db, Canonical(flows=[f for f in fixed if f.date in FIXED]))

    assert (summary["days"], summary["first_day"]) == (3, "2023-02-10")
    assert summary["rows"] == sum(a != b for a, b in zip(flows, fixed, strict=True))
    assert_close(contents(twin), contents(Twin(tmp_path / "direct.db")))
    assert twin.events("restate")[-1]["payload"] == summary


def test_a_restated_day_moves_the_position(toy):
    """X made 100 on day 15; the corrected figure is 160, so 60 more are available today."""
    before = toy.position("X")["available_units"]
    sync.restate(toy.db, Canonical(flows=[Flow("X", day(15), 160, 100, 90, 90), Flow("Y", day(15), 20, 20, 10, 10)]))
    assert toy.position("X")["available_units"] == before + 60
    assert toy.position("X", day(14))["available_units"] == 140
    assert toy.position("X", day(15))["available_units"] == 210


def test_restating_unchanged_figures_does_nothing(toy):
    same = [Flow("X", day(15), 100, 100, 90, 90), Flow("Y", day(15), 20, 20, 10, 10)]
    assert sync.restate(toy.db, Canonical(flows=same))["rows"] == 0
    assert toy.events("restate") == []


def test_only_recorded_days_can_be_restated(toy):
    with pytest.raises(ValueError, match="not a recorded day"):
        sync.restate(toy.db, Canonical(flows=[Flow("X", "2024-02-01", 1)]))
    with pytest.raises(KeyError):
        sync.restate(toy.db, Canonical(flows=[Flow("Q", day(3), 1)]))


def test_command_line_restate(tmp_path, capsys):
    from mm import tables
    from mm.__main__ import main

    original = paint.generate(60)
    tables.write(original, tmp_path / "exports")
    main(["build", str(tmp_path / "exports"), str(tmp_path / "twin.db")])
    fixed = paint.generate(60)
    tables.write(Canonical(**{**vars(fixed), "flows": corrected(list(fixed.flows))}), tmp_path / "exports")
    capsys.readouterr()
    main(["restate", str(tmp_path / "exports"), str(tmp_path / "twin.db"), "--from", "2023-02-01"])
    out = capsys.readouterr().out
    assert '"days": 2' in out and '"first_day": "2023-02-10"' in out
