import pytest

from eval.answer_key import Facts
from mm import ingest_supplygraph
from mm.twin import Twin


def test_ingest_keeps_both_copies_of_a_duplicated_column():
    data = ingest_supplygraph.load()
    ids = [s["id"] for s in data.skus]
    assert len(ids) == len(set(ids))
    duplicated = [i for i in ids if i.endswith("-B")]
    assert duplicated and all(i.removesuffix("-B") in ids for i in duplicated)
    assert len(data.flows) == len(ids) * len({f["date"] for f in data.flows})


def test_twin_agrees_with_the_answer_key(real):
    """The twin and the answer key are separate implementations of the same definitions."""
    twin, facts = Twin(real / "twin.db"), Facts(real / "raw.db")
    for sku in facts.sku_of.values():
        got, want = twin.position(sku), facts.position(sku)
        assert got["available_units"] == pytest.approx(want["available"], abs=0.1)
        assert got["open_backlog_units"] == pytest.approx(want["backlog"], abs=0.1)
    for group in "AMPS":
        assert twin.group(group)["spare_tons_per_day"] == pytest.approx(facts.spare(group), abs=0.01)


@pytest.mark.parametrize("sku,due", [("SOS001L12P", 7), ("ATN01K24P", 5), ("POV001L24P", 3)])
def test_feasibility_agrees_on_both_sides_of_the_limit(real, sku, due):
    twin, facts = Twin(real / "twin.db"), Facts(real / "raw.db")
    limit = twin.project(sku, 14, extra_qty=1, due_in_days=due)["max_feasible_extra_units"]
    for qty in (limit * 0.9, limit * 1.1):
        assert twin.project(sku, 14, qty, due)["feasible_without_shortfall"] == facts.feasible(sku, qty, due)
