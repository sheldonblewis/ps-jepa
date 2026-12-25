"""Evaluation: what a trained state holds about things the event stream never shows, against baselines.

    python -m psjepa.evaluate runs/psjepa.pt

Every estimator is a ridge regression fitted on the history before the split and scored after it.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Sequence

import torch
from torch import Tensor

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.model import PSJEPA
from psjepa.sim import Truth, supplier_queue
from psjepa.train import load, split


def ridge(x: Tensor, y: Tensor, penalty: float = 1e-2) -> Tensor:
    x = torch.cat([x, torch.ones(len(x), 1)], 1).double()
    return torch.linalg.solve(x.T @ x + penalty * torch.eye(x.shape[1]), x.T @ y.double())


def error(x: Tensor, y: Tensor, cut: int, squared: bool = False) -> float:
    """Fit on the rows before `cut`; the mean absolute (or squared) error on the rest."""
    weights = ridge(x[:cut], y[:cut])
    miss = torch.cat([x[cut:], torch.ones(len(x) - cut, 1)], 1).double() @ weights - y[cut:]
    return (miss**2 if squared else miss.abs()).mean().item()


@torch.no_grad()
def evaluate(model: PSJEPA, graph: Graph, events: Sequence[Event], truth: Truth, cut: int, draws: int = 16) -> dict:
    """Mean absolute error on supplier backlog, now and at each horizon, and Brier score on order lateness."""
    state = model.begin(graph)
    open_orders, late, settled, overdue = defaultdict(int), defaultdict(int), defaultdict(int), set()
    latents, ahead, visible, backlog, later, first = [], [], [], [], [], None
    orders, rates, outcomes, first_order = [], [], [], None
    for n, event in enumerate(events):
        model.apply(state, event)
        order, supplier, _ = event.entities
        if event.kind == "place":
            open_orders[supplier] += 1
            if n >= cut and first_order is None:
                first_order = len(orders)
            orders.append(torch.cat([state.read(state.row(order)), state.read(state.row(supplier))]))
            rates.append((late[supplier] + 1) / (settled[supplier] + 2))
            outcomes.append(float(truth.late[order]))
        elif event.kind == "ship":
            open_orders[supplier] -= 1
        elif event.kind == "overdue":
            overdue.add(order)
            late[supplier] += 1
            settled[supplier] += 1
        elif event.kind == "receive" and order not in overdue:
            settled[supplier] += 1

        if n >= cut and first is None:
            first = len(latents)
        latents.append(state.read(state.row(supplier)))
        ahead.append(model.predict(state, supplier, draws).mean(1))
        visible.append([float(open_orders[supplier])])
        backlog.append(float(truth.backlog(supplier, event.time)))
        later.append([float(truth.backlog(supplier, event.time + days)) for days in model.horizons])

    latents, ahead, visible = torch.stack(latents), torch.stack(ahead), torch.tensor(visible)
    backlog, later, nothing = torch.tensor(backlog), torch.tensor(later), torch.zeros(len(latents), 0)
    orders, rates, outcomes = torch.stack(orders), torch.tensor(rates)[:, None], torch.tensor(outcomes)
    report = {
        "backlog now": {
            "latent": error(latents, backlog, first),
            "open orders": error(visible, backlog, first),
            "mean": error(nothing, backlog, first),
        },
        "order late (Brier)": {
            "latent": error(orders, outcomes, first_order, squared=True),
            "supplier's rate so far": error(rates, outcomes, first_order, squared=True),
            "mean": error(torch.zeros(len(orders), 0), outcomes, first_order, squared=True),
        },
    }
    for k, days in enumerate(model.horizons):
        report[f"backlog in {days:g} days"] = {
            "predicted latent": error(ahead[:, k], later[:, k], first),
            "latent now": error(latents, later[:, k], first),
            "open orders": error(visible, later[:, k], first),
            "mean": error(nothing, later[:, k], first),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Score a trained PS-JEPA on the simulated supplier queue.")
    parser.add_argument("checkpoint")
    args = parser.parse_args()
    model, about = load(args.checkpoint)
    graph, events, truth = supplier_queue(days=about["days"], seed=about["seed"])
    for task, scores in evaluate(model, graph, events, truth, split(events)).items():
        print(task)
        for name, score in scores.items():
            print(f"  {name:24s} {score:.3f}")


if __name__ == "__main__":
    main()
