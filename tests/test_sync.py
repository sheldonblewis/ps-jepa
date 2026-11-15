import json
import re

import pytest

from mm import paint, store, sync, tables
from mm.records import Canonical, Flow, Material, PurchaseOrder, Requirement, Supplier, Upstream
from mm.twin import Twin

from .test_store import assert_close

EARLY, FULL = 120, 200
TABLES = (
    "sku",
    "flow",
    "balance",
    "group_day",
    "assumption",
    "supplier",
    "material",
    "bom",
    "purchase_order",
    "period",
    "product_period",
    "material_period",
    "supplier_period",
    "shortage",
)


def contents(twin):
    return {t: [tuple(row) for row in twin.db.execute(f"SELECT * FROM {t} ORDER BY 1, 2")] for t in TABLES}


@pytest.fixture(scope="module")
def grown(tmp_path_factory):
    """One twin built from 200 days, and one built from the first 120 and then updated to 200."""
    root = tmp_path_factory.mktemp("sync")
    store.build(paint.generate(FULL), root / "full.db").close()
    db = store.build(paint.generate(EARLY), root / "grown.db")
    summary = sync.update(db, paint.generate(FULL))
    db.close()
    return Twin(root / "full.db"), Twin(root / "grown.db"), summary


def test_updating_matches_building_from_the_full_source(grown):
    full, updated, _ = grown
    assert_close(contents(updated), contents(full))


def test_update_reports_what_it_applied(grown):
    full, updated, summary = grown
    assert summary["days"] == FULL - EARLY
    assert summary["flows"] == (FULL - EARLY) * 25
    assert summary["orders"] > 0 and summary["deliveries"] > 0
    assert summary["through"] == full.meta("as_of")
    assert updated.events("update")[-1]["payload"] == summary


def test_updating_twice_changes_nothing(grown, tmp_path):
    _, updated, _ = grown
    before = contents(updated)
    again = sync.update(updated.db, paint.generate(FULL))
    assert not any(value for key, value in again.items() if key != "through")
    assert contents(updated) == before
    assert len(updated.events("update")) == 1


def test_a_requirement_added_later_uses_nothing_in_arrears(toy):
    """X has made 3,000 units. A new material for it starts from its opening stock."""
    supply = Upstream(
        suppliers=[Supplier("S")],
        materials=[Material("M", "S", 1.0, 7, 500)],
        bom=[Requirement("X", "M", 2)],
        orders=[PurchaseOrder("PO1", "M", "2024-01-30", "2024-02-06", 100)],
    )
    summary = sync.update(toy.db, Canonical(upstream=supply))
    assert (summary["suppliers"], summary["materials"], summary["orders"]) == (1, 1, 1)
    assert toy.material("M")["on_hand_units"] == 500
    sync.update(toy.db, Canonical(flows=[Flow("X", "2024-01-31", production=40)], upstream=supply))
    assert toy.material("M")["on_hand_units"] == 420


def test_a_new_product_joins_from_its_first_day(toy):
    new = {"id": "Z", "source_column": "Z", "group": "G", "subgroup": "G1", "ton_per_unit": 0.1}
    flows = [Flow("Z", "2024-01-31", production=30, factory_issue=30, sales_order=5, delivery=5)]
    assert sync.update(toy.db, Canonical(skus=[new], flows=flows))["products"] == 1
    assert toy.position("Z")["available_units"] == 25
    assert toy.position("X")["as_of"] == "2024-01-31"


def test_history_is_not_revised(toy):
    before = toy.position("X")
    summary = sync.update(toy.db, Canonical(flows=[Flow("X", "2024-01-15", production=10_000)]))
    assert summary["days"] == 0
    assert toy.position("X") == before


def test_tables_round_trip(tmp_path):
    """Writing a source as CSV exports and reading it back builds the same twin."""
    tables.write(paint.generate(60), tmp_path / "export")
    store.build(tables.read(tmp_path / "export"), tmp_path / "read.db").close()
    store.build(paint.generate(60), tmp_path / "direct.db").close()
    assert contents(Twin(tmp_path / "read.db")) == contents(Twin(tmp_path / "direct.db"))


def test_tables_follow_a_mapping(tmp_path):
    (tmp_path / "items.csv").write_text("Item No,Family\nA1,Paint\n")
    (tmp_path / "moves.csv").write_text("Posting Date,Item No,Made,Ordered\n2024-03-01,A1,10,4\n2024-03-02,A1,12,\n")
    (tmp_path / "mapping.toml").write_text(
        'source = "Acme"\n'
        '[products]\nfile = "items.csv"\ncolumns = { sku = "Item No", group = "Family" }\n'
        '[flows]\nfile = "moves.csv"\n'
        'columns = { date = "Posting Date", sku = "Item No", production = "Made", sales_order = "Ordered" }\n'
    )
    data = tables.read(tmp_path)
    assert data.source == "Acme"
    assert data.skus[0]["group"] == "Paint"
    assert list(data.flows) == [Flow("A1", "2024-03-01", 10, 0, 0, 4), Flow("A1", "2024-03-02", 12, 0, 0, 0)]
    assert data.upstream is None


@pytest.mark.parametrize(
    ("flows", "message"),
    [
        ("date,sku,production\n2024-03-01,B9,1\n", "flows.csv:2: unknown sku 'B9'"),
        ("date,sku,production\n01/03/2024,A1,1\n", "flows.csv:2: date is not an ISO date"),
        ("date,sku,production\n2024-03-01,A1,lots\n", "flows.csv:2: production is not a number"),
        ("day,sku\n", "missing column(s) ['date']"),
    ],
)
def test_bad_rows_are_reported_with_file_and_line(tmp_path, flows, message):
    (tmp_path / "products.csv").write_text("sku\nA1\n")
    (tmp_path / "flows.csv").write_text(flows)
    with pytest.raises(ValueError, match=re.escape(message)):
        list(tables.read(tmp_path).flows)


def partitioned(directory, canonical):
    """Write a source with one flow file per day, as a daily ERP export would."""
    tables.write(canonical, directory)
    lines = (directory / "flows.csv").read_text().splitlines()
    (directory / "flows.csv").unlink()
    (directory / "flows").mkdir()
    by_day = {}
    for line in lines[1:]:
        by_day.setdefault(line.split(",")[0], []).append(line)
    for day, rows in by_day.items():
        (directory / "flows" / f"{day}.csv").write_text("\n".join([lines[0], *rows]) + "\n")


def test_partitioned_flows_build_the_same_twin(tmp_path):
    partitioned(tmp_path / "parts", paint.generate(60))
    store.build(tables.read(tmp_path / "parts"), tmp_path / "parts.db").close()
    store.build(paint.generate(60), tmp_path / "direct.db").close()
    assert contents(Twin(tmp_path / "parts.db")) == contents(Twin(tmp_path / "direct.db"))


def test_reading_a_day_range_skips_files_named_outside_it(tmp_path):
    partitioned(tmp_path / "parts", paint.generate(60))
    (tmp_path / "parts" / "flows" / "2023-01-05.csv").write_text("not,a,valid,file\n")
    days = {f.date for f in tables.read(tmp_path / "parts", first_day="2023-02-01").flows}
    assert min(days) == "2023-02-01" and max(days) == "2023-03-01"
    with pytest.raises(ValueError):
        list(tables.read(tmp_path / "parts").flows)


def test_command_line_update_reads_only_new_days(tmp_path, capsys):
    from mm.__main__ import main

    partitioned(tmp_path / "parts", paint.generate(90))
    main(["build", str(tmp_path / "parts"), str(tmp_path / "twin.db")])
    partitioned(tmp_path / "later", paint.generate(100))
    for old in (tmp_path / "later" / "flows").glob("2023-01-*.csv"):
        old.write_text("corrupt\n")
    capsys.readouterr()
    main(["update", str(tmp_path / "later"), str(tmp_path / "twin.db")])
    assert json.loads(capsys.readouterr().out)["days"] == 10
