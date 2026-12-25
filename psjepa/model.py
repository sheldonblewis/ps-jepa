"""The learned half: what an event does to the latents, the predictor, and the loss that trains both."""

from __future__ import annotations

import copy
import math
from bisect import bisect_right
from collections.abc import Iterable, Sequence

import torch
import torch.nn.functional as F
from torch import Tensor, nn

from psjepa.events import Event
from psjepa.graph import Graph
from psjepa.schema import Schema
from psjepa.state import WorldState

HORIZONS = (1.0, 7.0, 21.0, 60.0)  # days
ROLES = 8


class Encoder(nn.Module):
    """Rewrites the entities an event names, then the ones downstream of them, and no others."""

    def __init__(self, schema: Schema, kinds: Iterable[str] = (), width: int = 64, values: int = 4, hops: int = 3):
        super().__init__()
        self.schema, self.values, self.hops = schema, values, hops
        self.kind = {kind: n for n, kind in enumerate(dict.fromkeys((*schema.kinds, *kinds)))}
        self.origins = nn.Embedding(len(schema.types), width)
        self.statuses = nn.Embedding(len(schema.label), width)
        self.kinds = nn.Embedding(len(self.kind), width)
        self.roles = nn.Embedding(ROLES, width)
        self.measure = nn.Linear(values + 1, width)
        self.land = nn.GRUCell(2 * width, width)
        self.spread = nn.GRUCell(2 * width, width)

    def origin(self, type: str) -> Tensor:
        return self.origins.weight[self.schema.number[type]]

    def begin(self, graph: Graph) -> WorldState:
        return WorldState(graph, self.origin)

    def apply(self, state: WorldState, event: Event) -> list[int]:
        graph, rows = state.graph, [state.row(id) for id in event.entities]
        for row in rows:
            state.advance(row, event.kind, (graph.ids[other] for other in rows if other != row))

        what = self.kinds.weight[self.kind[event.kind]]
        values = [*event.values[: self.values], *[0.0] * (self.values - len(event.values))]
        changed = {}
        for place, row in enumerate(rows):
            numbers = what.new_tensor([*values, math.log1p(state.since(row, event.time))])
            signal = what + self.roles.weight[min(place, ROLES - 1)] + self.statuses.weight[state.status[row]]
            others = [state.read(other) for other in rows if other != row]
            context = torch.stack(others).mean(0) if others else torch.zeros_like(what)
            changed[row] = self.land(torch.cat([signal + self.measure(numbers), context]), state.read(row))
        for layer in graph.downstream(rows, self.hops):
            for row in layer:
                message = torch.stack([changed[source] for source in graph.into[row] if source in changed]).mean(0)
                status = self.statuses.weight[state.status[row]]
                changed[row] = self.spread(torch.cat([message, status]), state.read(row))
        state.write(changed, event.time)
        return list(changed)


class Predictor(nn.Module):
    """g(s, q, k, z): the latent k days ahead, for one draw of z."""

    def __init__(self, schema: Schema, width: int = 64, noise: int = 8, horizons: int = len(HORIZONS)):
        super().__init__()
        self.noise = noise
        self.statuses = nn.Embedding(len(schema.label), width)
        self.ahead = nn.Embedding(horizons, width)
        self.net = nn.Sequential(nn.Linear(3 * width + noise, 2 * width), nn.GELU(), nn.Linear(2 * width, width))

    def forward(self, latent: Tensor, status: Tensor, horizon: Tensor, z: Tensor | None = None) -> Tensor:
        if z is None:
            z = torch.randn(*latent.shape[:-1], self.noise, device=latent.device)
        return self.net(torch.cat([latent, self.statuses(status), self.ahead(horizon), z], -1))


class PSJEPA(nn.Module):
    def __init__(
        self,
        schema: Schema,
        kinds: Iterable[str] = (),
        width: int = 64,
        noise: int = 8,
        horizons: Sequence[float] = HORIZONS,
        hops: int = 3,
    ):
        super().__init__()
        self.config = {"kinds": tuple(kinds), "width": width, "noise": noise, "horizons": tuple(horizons), "hops": hops}
        self.horizons = tuple(horizons)
        self.encoder = Encoder(schema, kinds, width, hops=hops)
        self.target = copy.deepcopy(self.encoder).requires_grad_(False)
        self.predictor = Predictor(schema, width, noise, len(self.horizons))

    def begin(self, graph: Graph) -> WorldState:
        return self.encoder.begin(graph)

    def apply(self, state: WorldState, event: Event) -> list[int]:
        return self.encoder.apply(state, event)

    @torch.no_grad()
    def predict(self, state: WorldState, id: str, draws: int = 16) -> Tensor:
        """A tensor of (horizon, draw, width)."""
        row = state.row(id)
        shape = (len(self.horizons), draws)
        latent = state.read(row).expand(*shape, -1)
        status = torch.full(shape, state.status[row], device=latent.device)
        horizon = torch.arange(shape[0], device=latent.device)[:, None].expand(shape)
        return self.predictor(latent, status, horizon)

    def loss(
        self,
        online: WorldState,
        target: WorldState,
        events: Sequence[Event],
        ahead: Sequence[Event] = (),
        draws: int = 4,
    ) -> Tensor:
        """Predict the target encoder's latent k days on, scored on the closest of `draws` predictions.

        Both states advance through `events`. `ahead` is what happens next: a copy of the target state
        runs on through it, so a prediction made late in `events` still has something to be scored on.
        """
        seen, times, later = [], {}, {}

        def note(state: WorldState, event: Event) -> None:
            for row in self.target.apply(state, event):
                times.setdefault(row, []).append(event.time)
                later.setdefault(row, []).append(state.read(row))

        for event in events:
            for row in self.encoder.apply(online, event):
                seen.append((row, event.time, online.read(row), online.status[row]))
            with torch.no_grad():
                note(target, event)
        with torch.no_grad():
            beyond = target.snapshot()
            for event in ahead:
                note(beyond, event)

        end, latents, statuses, horizons, goals = (ahead or events)[-1].time, [], [], [], []
        for row, time, latent, status in seen:
            for n, days in enumerate(self.horizons):
                if time + days > end:
                    break
                latents.append(latent)
                statuses.append(status)
                horizons.append(n)
                goals.append(later[row][bisect_right(times[row], time + days) - 1])
        if not goals:
            return next(self.predictor.parameters()).new_zeros(())

        latent = torch.stack(latents)[None].expand(draws, -1, -1)
        status = torch.tensor(statuses, device=latent.device).expand(draws, -1)
        horizon = torch.tensor(horizons, device=latent.device).expand(draws, -1)
        goal = torch.stack(goals).expand(draws, -1, -1)
        distance = F.smooth_l1_loss(self.predictor(latent, status, horizon), goal, reduction="none").mean(-1)
        return distance.min(0).values.mean()

    @torch.no_grad()
    def follow(self, decay: float = 0.996) -> None:
        """Move the target encoder a little toward the trained one."""
        for slow, fast in zip(self.target.parameters(), self.encoder.parameters(), strict=True):
            slow.lerp_(fast, 1 - decay)
