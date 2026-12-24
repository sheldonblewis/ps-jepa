import pytest

torch = pytest.importorskip("torch")

from psjepa.events import Event  # noqa: E402
from psjepa.graph import Graph  # noqa: E402
from psjepa.model import PSJEPA, Readouts  # noqa: E402
from psjepa.schema import MANUFACTURER  # noqa: E402
from psjepa.sim import supplier_queue  # noqa: E402
from psjepa.tokens import EntityTokens, LoRA, adapt  # noqa: E402
from psjepa.train import fit  # noqa: E402


@pytest.fixture
def plant():
    """S1 supplies M1, which P1 is made from. S2 supplies M2, which nothing here uses."""
    graph = Graph(MANUFACTURER)
    for id, type in [("S1", "supplier"), ("S2", "supplier"), ("M1", "material"), ("M2", "material")]:
        graph.add(id, type)
    graph.add("P1", "product")
    graph.add("PO1", "purchase_order")
    graph.link("S1", "M1")
    graph.link("S2", "M2")
    graph.link("M1", "P1")
    return graph


def order(time, kind):
    return Event(time, "purchasing", kind, ("PO1", "S1", "M1"))


def status(state, id):
    return MANUFACTURER.label[state.status[state.row(id)]][1]


def test_an_event_rewrites_the_entities_it_names_and_those_downstream(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    changed = model.apply(state, order(0, "place"))
    assert {plant.ids[row] for row in changed} == {"PO1", "S1", "M1", "P1"}
    assert set(state.latent) == set(changed)


def test_status_follows_the_rules(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    seen = []
    for time, kind in enumerate(["place", "confirm", "ship", "overdue", "receive", "overdue"]):
        model.apply(state, order(time, kind))
        seen.append(status(state, "PO1"))
    assert seen == ["placed", "confirmed", "shipped", "late", "received", "received"]


def test_transitions_are_counted_overall_and_by_supplier(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    for time, kind in enumerate(["place", "confirm", "ship"]):
        model.apply(state, order(time, kind))
    placed, confirmed, shipped = 0, 1, 2
    for matrix in (state.transitions.matrix("purchase_order"), state.transitions.matrix("purchase_order", "S1")):
        assert matrix[placed, confirmed] == 0.5 and matrix[placed, placed] == 0.5
        assert matrix[confirmed, shipped] == 1
    assert state.transitions.matrix("purchase_order", steps=2)[placed, shipped] == 0.5


def test_a_snapshot_stays_as_it_was(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    model.apply(state, order(0, "place"))
    before = state.snapshot()
    kept = before.read(before.row("S1")).clone()
    model.apply(state, order(1, "confirm"))
    assert torch.equal(before.read(before.row("S1")), kept)
    assert not torch.equal(state.read(state.row("S1")), kept)
    assert status(before, "PO1") == "placed" and status(state, "PO1") == "confirmed"
    assert state.version == before.version + 1


def test_prediction_gives_every_horizon_and_draws_differ(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    model.apply(state, order(0, "place"))
    ahead = model.predict(state, "S1", draws=5)
    assert ahead.shape == (4, 5, 64)
    assert not torch.equal(ahead[0, 0], ahead[0, 1])


def test_the_loss_trains_the_encoder_and_predictor_and_the_target_follows():
    graph, events, _ = supplier_queue(days=90)
    model = PSJEPA(MANUFACTURER)
    start = [p.clone() for p in model.target.parameters()]
    loss = model.loss(model.begin(graph), model.target.begin(graph), events)
    loss.backward()
    assert loss.item() > 0
    assert model.encoder.land.weight_ih.grad.abs().sum() > 0
    assert model.predictor.net[0].weight.grad.abs().sum() > 0
    assert all(p.grad is None for p in model.target.parameters())
    assert all(torch.equal(a, b) for a, b in zip(start, model.target.parameters(), strict=True))

    losses = list(fit(model, graph, events, window=200))
    assert len(losses) == -(-len(events) // 200) and all(torch.isfinite(torch.tensor(losses)))
    assert any(not torch.equal(a, b) for a, b in zip(start, model.target.parameters(), strict=True))


def test_the_simulation_repeats_and_its_backlog_is_a_count():
    graph, events, truth = supplier_queue(days=120, seed=3)
    again = supplier_queue(days=120, seed=3)
    assert events == again[1] and truth == again[2]
    assert [e.time for e in events] == sorted(e.time for e in events)
    assert all(e.entities[0] in graph.index for e in events)
    assert min(backlog for _, _, backlog in truth) >= 0 and max(backlog for _, _, backlog in truth) > 1


def test_an_entity_token_embeds_as_the_projected_latent(plant):
    model = PSJEPA(MANUFACTURER)
    state = model.begin(plant)
    model.apply(state, order(0, "place"))
    embedding = torch.nn.Embedding(12, 32)
    tokens = EntityTokens(embedding)
    token = tokens.assign(["S1", "P1"], first=10)
    prompt = torch.tensor([[1, token["S1"], 2, token["P1"]]])
    embedded = tokens(prompt, state)
    assert torch.equal(embedded[0, 0], embedding.weight[1]) and torch.equal(embedded[0, 2], embedding.weight[2])
    assert torch.allclose(embedded[0, 1], tokens.project(state.read(state.row("S1"))))
    assert torch.allclose(embedded[0, 3], tokens.project(state.read(state.row("P1"))))
    embedded.sum().backward()
    assert model.encoder.land.weight_ih.grad is not None


def test_adapt_freezes_the_model_and_starts_as_no_change():
    class Block(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.q_proj, self.other = torch.nn.Linear(8, 8), torch.nn.Linear(8, 8)

        def forward(self, x):
            return self.other(self.q_proj(x))

    block, x = Block(), torch.randn(3, 8)
    before = block(x)
    adapt(block, rank=2)
    assert isinstance(block.q_proj, LoRA) and isinstance(block.other, torch.nn.Linear)
    assert torch.equal(block(x), before)
    assert {name for name, p in block.named_parameters() if p.requires_grad} == {
        "q_proj.down.weight",
        "q_proj.up.weight",
    }


def test_readouts_leave_the_latent_alone():
    latent = torch.randn(5, 64, requires_grad=True)
    out = Readouts(["backlog", "late"])(latent)
    assert out["backlog"].shape == (5,)
    sum(out.values()).sum().backward()
    assert latent.grad is None
