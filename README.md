# PS-JEPA

https://www.sheldon-lewis.com/research/persistent-world-state

Every entity (a supplier, a material, a machine, an order) has one row in the state, holding a status set by rule and a learned latent. Streams write events into it and any number of language models read it.

```
pip install -e '.[dev]'
pytest
```

```python
from psjepa.model import PSJEPA
from psjepa.schema import MANUFACTURER
from psjepa.sim import supplier_queue
from psjepa.train import fit

graph, events, backlog = supplier_queue()
model = PSJEPA(MANUFACTURER)
losses = list(fit(model, graph, events))

state = model.begin(graph)
for event in events:
    model.apply(state, event)
model.predict(state, "SUP-01")
```

| file | contents |
|---|---|
| `schema.py` | entity types, statuses, transition rules |
| `graph.py` | entities and the links between them |
| `state.py` | the state table, snapshots, transition counts |
| `model.py` | event encoder, predictor, loss, readouts |
| `tokens.py` | entity tokens and LoRA adapters |
| `train.py` | training loop |
| `sim.py` | simulated supplier queue |
