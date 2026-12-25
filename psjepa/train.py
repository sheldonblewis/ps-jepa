"""Training: pass after pass over a history, with the state carried from one window to the next.

python -m psjepa.train --days 730 --passes 20 --out runs/psjepa.pt
"""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from pathlib import Path
from statistics import fmean

import torch

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.model import PSJEPA
from psjepa.schema import MANUFACTURER
from psjepa.sim import supplier_queue

HELD_OUT = 0.2  # the last part of a history, by time, that training never sees


def split(events: Sequence[Event], held_out: float = HELD_OUT) -> int:
    """The index of the first held-out event."""
    return bisect_right([event.time for event in events], events[-1].time * (1 - held_out))


def windows(model: PSJEPA, events: Sequence[Event], start: int, stop: int, size: int) -> Iterator[tuple]:
    """Each window of events[start:stop], with the events of the days after it that its targets need."""
    times = [event.time for event in events[:stop]]
    for a in range(start, stop, size):
        b = min(a + size, stop)
        yield events[a:b], events[b : bisect_right(times, times[b - 1] + max(model.horizons))]


def fit(
    model: PSJEPA,
    graph: Graph,
    events: Sequence[Event],
    passes: int = 1,
    window: int = 512,
    lr: float = 3e-4,
    decay: float = 0.996,
    optimizer: torch.optim.Optimizer | None = None,
) -> Iterator[float]:
    """Yields the loss on each window. Gradients stop at a window's start; the state does not."""
    optimizer = optimizer or torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=lr)
    for _ in range(passes):
        online, target = model.begin(graph), model.target.begin(graph)
        for now, ahead in windows(model, events, 0, len(events), window):
            loss = model.loss(online, target, now, ahead)
            optimizer.zero_grad()
            if loss.requires_grad:
                loss.backward()
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                model.follow(decay)
            online.detach()
            yield loss.item()


@torch.no_grad()
def held_out_loss(model: PSJEPA, graph: Graph, events: Sequence[Event], cut: int, window: int = 512) -> float:
    """The loss on events[cut:], from the state the events before them leave."""
    online, target = model.begin(graph), model.target.begin(graph)
    for event in events[:cut]:
        model.encoder.apply(online, event)
        model.target.apply(target, event)
    return fmean(model.loss(online, target, *pair).item() for pair in windows(model, events, cut, len(events), window))


def save(model: PSJEPA, path: str | Path, **about) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    torch.save({"config": model.config, "weights": model.state_dict(), "about": about}, path)


def load(path: str | Path) -> tuple[PSJEPA, dict]:
    saved = torch.load(path, weights_only=True)
    model = PSJEPA(MANUFACTURER, **saved["config"])
    model.load_state_dict(saved["weights"])
    return model.eval(), saved["about"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Train PS-JEPA on the simulated supplier queue.")
    parser.add_argument("--days", type=int, default=730)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--passes", type=int, default=20)
    parser.add_argument("--window", type=int, default=512)
    parser.add_argument("--width", type=int, default=64)
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--out", default="runs/psjepa.pt")
    args = parser.parse_args()

    torch.manual_seed(args.seed)
    graph, events, _ = supplier_queue(days=args.days, seed=args.seed)
    cut = split(events)
    model = PSJEPA(MANUFACTURER, width=args.width)
    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr)
    print(f"{len(events)} events, {cut} to train on, {len(graph)} entities")
    for n in range(args.passes):
        trained = fmean(fit(model, graph, events[:cut], window=args.window, optimizer=optimizer))
        held_out = held_out_loss(model, graph, events, cut, args.window)
        print(f"pass {n + 1:3d}  train {trained:.4f}  held out {held_out:.4f}")
        save(model, args.out, days=args.days, seed=args.seed)


if __name__ == "__main__":
    main()
