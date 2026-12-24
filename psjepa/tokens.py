"""Entity tokens: how a language model reads the state."""

from __future__ import annotations

from collections.abc import Iterable

import torch
from torch import Tensor, nn

from psjepa.state import WorldState


class EntityTokens(nn.Module):
    """Embeds a prompt, with each entity's token embedded as W · s_e(t) from the state as it is now."""

    def __init__(self, embedding: nn.Embedding, width: int = 64):
        super().__init__()
        self.embedding = embedding
        self.project = nn.Linear(width, embedding.embedding_dim, bias=False)
        self.entity: dict[int, str] = {}

    def assign(self, ids: Iterable[str], first: int) -> dict[str, int]:
        """Give each entity one of the token ids from `first` on, which the tokenizer has set aside."""
        token = {id: first + n for n, id in enumerate(ids)}
        self.entity.update((n, id) for id, n in token.items())
        return token

    def forward(self, input_ids: Tensor, state: WorldState) -> Tensor:
        embedded = self.embedding(input_ids)
        for token in set(input_ids.unique().tolist()) & self.entity.keys():
            latent = state.read(state.row(self.entity[token]))
            embedded = torch.where((input_ids == token)[..., None], self.project(latent).to(embedded), embedded)
        return embedded


class LoRA(nn.Module):
    def __init__(self, layer: nn.Linear, rank: int = 8, alpha: float = 16.0):
        super().__init__()
        self.layer = layer.requires_grad_(False)
        self.down = nn.Linear(layer.in_features, rank, bias=False)
        self.up = nn.Linear(rank, layer.out_features, bias=False)
        self.scale = alpha / rank
        nn.init.zeros_(self.up.weight)

    def forward(self, x: Tensor) -> Tensor:
        return self.layer(x) + self.scale * self.up(self.down(x))


def adapt(model: nn.Module, names: Iterable[str] = ("q_proj", "v_proj"), rank: int = 8) -> nn.Module:
    """Freeze a language model and put a low-rank adapter on each linear layer called one of `names`."""
    model.requires_grad_(False)
    for parent in list(model.modules()):
        for name, child in list(parent.named_children()):
            if name in names and isinstance(child, nn.Linear):
                setattr(parent, name, LoRA(child, rank))
    return model
