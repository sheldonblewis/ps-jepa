"""Training: one pass after another over a history, with the state carried between windows."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

import torch

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.model import PSJEPA


def fit(
    model: PSJEPA,
    graph: Graph,
    events: Sequence[Event],
    passes: int = 1,
    window: int = 512,
    lr: float = 3e-4,
    decay: float = 0.996,
) -> Iterator[float]:
    """Yields the loss on each window. Gradients stop at a window's start; the state does not."""
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr)
    for _ in range(passes):
        online, target = model.begin(graph), model.target.begin(graph)
        for start in range(0, len(events), window):
            loss = model.loss(online, target, events[start : start + window])
            optimizer.zero_grad()
            if loss.requires_grad:
                loss.backward()
                optimizer.step()
                model.follow(decay)
            online.detach()
            yield loss.item()
