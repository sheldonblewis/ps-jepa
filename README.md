# PS-JEPA

https://www.sheldon-lewis.com/research/persistent-world-state

Every entity (a supplier, a material, a machine, an order) has one row in the state, holding a status set by rule and a learned latent. Streams write events into it and any number of language models read it.

```
pip install -e '.[dev,model]'
pytest
```

## psjepa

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
| `record.py` | events from an `mm` twin's purchase orders |

## mm

A queryable model of one manufacturer, built from CSV exports and served as MCP tools.

```
pip install -e '.[dev,serve]'
mm build   exports/ twin.db
mm update  exports/ twin.db
mm restate exports/ twin.db --from 2024-11-01
mm serve   twin.db
```

The export layout is in `mm/tables.py`. `python -m mm.paint exports/paint` writes an example company.

| file | contents |
|---|---|
| `store.py`, `sync.py`, `database.py` | build, update, restate, transactions |
| `twin.py` | queries |
| `history.py` | replaced values and monthly summaries |
| `upstream.py` | suppliers, materials, purchase orders |
| `bench.py` | `python -m mm.bench supply` times builds and queries |

## Data

SupplyGraph (LGPL-2.1) is in `data/raw/supplygraph/`. Tables derived from Willems (2008) and BPI Challenge 2019 (CC BY 4.0) are in `data/reference/`.
