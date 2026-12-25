import pytest
import torch

from psjepa.evaluate import evaluate
from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.model import PSJEPA
from psjepa.schema import MANUFACTURER
from psjepa.sim import supplier_queue
from psjepa.tokens import EntityTokens, LoRA, adapt
from psjepa.train import fit, held_out_loss, load, save, split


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


def test_targets_past_the_window_train_the_long_horizons():
    graph, events, _ = supplier_queue(days=120)
    model, cut = PSJEPA(MANUFACTURER), split(events, held_out=0.75)
    assert events[cut - 1].time < 60
    for ahead in ([], events[cut:]):
        model.zero_grad()
        model.loss(model.begin(graph), model.target.begin(graph), events[:cut], ahead).backward()
        trained = model.predictor.ahead.weight.grad.abs().sum(1) > 0
        assert trained.tolist() == [True, True, True, bool(ahead)]


def test_the_simulation_repeats_and_hides_most_of_the_backlog():
    graph, events, truth = supplier_queue(days=120, seed=3)
    again = supplier_queue(days=120, seed=3)
    assert events == again[1] and truth == again[2]
    assert [e.time for e in events] == sorted(e.time for e in events)
    assert all(id in graph.index for e in events for id in e.entities)
    placed = sum(e.kind == "place" for e in events)
    assert sum(len(jobs) for jobs in truth.arrived.values()) > 2 * placed
    assert all(truth.backlog("SUP-00", day) >= 0 for day in range(120))
    assert any(truth.late.values()) and not all(truth.late.values())


def test_a_saved_model_loads_as_the_same_model(tmp_path):
    graph, events, _ = supplier_queue(days=30)
    model = PSJEPA(MANUFACTURER, width=16, horizons=(1.0, 7.0))
    save(model, tmp_path / "runs" / "model.pt", days=30, seed=0)
    loaded, about = load(tmp_path / "runs" / "model.pt")
    assert about == {"days": 30, "seed": 0} and loaded.horizons == (1.0, 7.0)
    states = [m.begin(graph) for m in (model, loaded)]
    for event in events[:20]:
        model.apply(states[0], event)
        loaded.apply(states[1], event)
    assert all(torch.equal(states[0].latent[row], states[1].latent[row]) for row in states[0].latent)


def test_evaluation_scores_every_task_against_its_baselines():
    graph, events, truth = supplier_queue(days=150)
    model, cut = PSJEPA(MANUFACTURER, width=16), split(events)
    assert 0 < cut < len(events) and events[cut].time > 0.8 * events[-1].time
    assert held_out_loss(model, graph, events, cut) > 0
    report = evaluate(model, graph, events, truth, cut, draws=2)
    assert list(report) == ["backlog now", "order late (Brier)", *(f"backlog in {k} days" for k in (1, 7, 21, 60))]
    assert set(report["backlog now"]) == {"latent", "open orders", "mean"}
    assert all(score >= 0 and score == score for scores in report.values() for score in scores.values())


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
