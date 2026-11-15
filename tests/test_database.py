import sqlite3

import pytest

from mm import database, sync
from mm.database import SchemaMismatch, transaction
from mm.records import Canonical, Flow, Material, PurchaseOrder, Supplier, Upstream
from mm.twin import Twin

from .test_upstream import plant  # noqa: F401


def counts(twin):
    return [
        twin.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("day", "flow", "purchase_order", "event")
    ]


def test_a_failed_update_leaves_the_twin_as_it_was(plant):  # noqa: F811
    """The day is valid, the order is not; neither may land."""
    before, as_of = counts(plant), plant.meta("as_of")
    bad = Canonical(
        flows=[Flow("X", "2024-01-31", production=100)],
        upstream=Upstream(
            suppliers=[Supplier("S1")],
            materials=[Material("M1", "S1", 3.0, 15, 7000), Material("M2", "S2", 0.5, 5, 100_000)],
            orders=[PurchaseOrder("PO9", "nope", "2024-01-31", "2024-02-10", 5)],
        ),
    )
    with pytest.raises(KeyError):
        sync.update(plant.db, bad)
    assert (counts(plant), plant.meta("as_of")) == (before, as_of)
    assert not plant.db.in_transaction


def test_a_change_to_an_unknown_supplier_is_refused(plant):  # noqa: F811
    switch = Canonical(upstream=Upstream(materials=[Material("M1", "S9", 3.0, 15, 7000)]))
    with pytest.raises(sqlite3.IntegrityError):
        sync.update(plant.db, switch)
    assert plant.material("M1")["supplier"] == "S1"


def test_an_inner_failure_rolls_back_only_the_inner_block(plant):  # noqa: F811
    with transaction(plant.db):
        plant.db.execute("INSERT INTO data_issue VALUES ('kept')")
        with pytest.raises(RuntimeError), transaction(plant.db):
            plant.db.execute("INSERT INTO data_issue VALUES ('dropped')")
            raise RuntimeError
    issues = [text for (text,) in plant.db.execute("SELECT text FROM data_issue")]
    assert "kept" in issues and "dropped" not in issues


def test_readers_see_the_last_commit_while_a_writer_works(plant):  # noqa: F811
    path = plant.db.execute("PRAGMA database_list").fetchone()["file"]
    reader = Twin(path, readonly=True)
    before = reader.position("X")["available_units"]
    with transaction(plant.db):
        plant.append_day("2024-01-31", [Flow("X", "2024-01-31", production=500)])
        assert reader.position("X")["available_units"] == before
    assert reader.position("X")["available_units"] == before + 500


def test_a_twin_from_another_schema_version_is_refused(plant):  # noqa: F811
    path = plant.db.execute("PRAGMA database_list").fetchone()["file"]
    plant.db.execute("PRAGMA user_version = 1")
    with pytest.raises(SchemaMismatch, match="rebuild"):
        database.connect(path)


def test_the_twin_is_in_wal_mode(plant):  # noqa: F811
    assert plant.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
