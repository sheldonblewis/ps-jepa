# manufacturer-model

PS-JEPA, a shared and persistent world state for LLM agents inside a manufacturer, and the exact record it sits beside. The design is written up in [A shared, persistent world state for LLM agents](https://www.sheldon-lewis.com/research/persistent-world-state).

## PS-JEPA

Every entity (a supplier, a material, a machine, an order) has one row in the state, holding a status set by rule and a learned latent. Streams write events into it and any number of language models read it.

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
    model.apply(state, event)  # rewrites the entities named and those downstream
model.predict(state, "SUP-01")  # latents 1, 7, 21 and 60 days ahead, one per draw of z
```

- `psjepa/schema.py` has the entity types, their statuses and the rules that move them. `psjepa/graph.py` holds the links an update travels along.
- `psjepa/state.py` is the state table. Rows are replaced, never edited, so a reader's snapshot stays fixed while writes continue. It also counts status transitions, overall and per supplier, which is the baseline the latent has to beat.
- `psjepa/model.py` has the event update, the predictor `g(s, q, k, z)`, the loss against a moving-average target encoder, and linear readouts.
- `psjepa/tokens.py` embeds an entity's token as `W · s_e(t)` and adds LoRA adapters to a frozen language model.
- `psjepa/sim.py` simulates suppliers working through order queues that no record shows. `psjepa/record.py` replays the purchase orders of a twin built by `mm`.

The code is tested (`pip install -e '.[dev,model]'`, then `pytest`). It has not been trained at scale and there are no results yet.

## The exact record

`mm` is a queryable model of one manufacturer for LLM agents. It is built from the company's exports (production, orders, deliveries, suppliers, materials, purchase orders), kept up to date as new data arrives, and served to an agent as MCP tools. Things that change, like a material's supplier or cost, keep their old values with dates, so a question about a past day gets that day's answer.

```
pip install -e '.[dev,serve]'
mm build   exports/ twin.db
mm update  exports/ twin.db                     # new days only, all or nothing
mm restate exports/ twin.db --from 2024-11-01   # re-read days the source corrected
mm serve   twin.db                              # MCP over stdio
```

The export layout is described in `mm/tables.py`. `python -m mm.paint exports/paint` writes an example company to try it on.

## Does it help?

`eval/` asks Claude 38 questions about SupplyGraph (Wasi et al. 2024), seven months of daily data for 41 products at an FMCG manufacturer. Every arm gets the same written definitions; only the access differs. Opus 5.5, one run per question:

| access | correct | $ / question | s / question |
|---|---|---|---|
| the model's tools | 32/32 covered, 0/6 not covered | 0.032 | 9 |
| read-only SQL on the raw tables | 38/38 | 0.111 | 31 |
| both | 14/14 | 0.053 | 17 |

Accuracy is the same where the tools apply, at about a third of the cost and time. On the six questions the tools don't cover, it said so rather than guessing. Two caveats: the SQL arm was given exact metric definitions, which is the easy case for it, and the run predates most of the tools (it uses 8 of the current 20). Transcripts and token counts are in `results/2026-11-06-opus-medium`; `python -m eval.run --dry-run` runs offline.

## Scale

Reads come from running totals kept per product, so they don't touch history. Synthetic data, M4 laptop:

| flow rows | purchase orders | build | position | supplier delay what-if | daily update |
|---|---|---|---|---|---|
| 547,500 | 146,353 | 6 s | 0.03 ms | 34 ms | 0.3 s |
| 7,300,000 | 1,950,908 | 89 s | 0.03 ms | 379 ms | 4.4 s |

The what-if steps the whole company forward, so it grows with size. `python -m mm.bench supply` reproduces this.

## Layout

- `mm/store.py` builds and appends, `mm/sync.py` updates and restates, and `mm/database.py` owns transactions: nested writes become savepoints, so an update lands whole or not at all.
- `mm/twin.py` answers questions. `mm/history.py` keeps replaced values and monthly summaries; `mm/upstream.py` handles suppliers, materials and orders.
- `eval/answer_key.py` recomputes every expected answer from the raw tables without importing `mm`.

## Limits

One company per SQLite file and one writer at a time. It reads CSV exports, not a live ERP. Stock isn't split by plant, and there are no units of measure or currencies. A changed fact is dated to when the model saw it, not when it changed. It has only been run on public and synthetic data: the supplier side uses a paint company's real network (Willems 2008) and real supplier lateness (BPI Challenge 2019), with a simulated day-to-day history.

## Data

SupplyGraph (LGPL-2.1) is in `data/raw/supplygraph/`. Tables derived from Willems (2008) and BPI Challenge 2019 (CC BY 4.0) are in `data/reference/`.
