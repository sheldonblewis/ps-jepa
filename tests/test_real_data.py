from mm import ingest_supplygraph


def test_ingest_keeps_both_copies_of_a_duplicated_column():
    data = ingest_supplygraph.load()
    ids = [s["id"] for s in data.skus]
    assert len(ids) == len(set(ids))
    duplicated = [i for i in ids if i.endswith("-B")]
    assert duplicated and all(i.removesuffix("-B") in ids for i in duplicated)
    assert len(data.flows) == len(ids) * len({f.date for f in data.flows})
