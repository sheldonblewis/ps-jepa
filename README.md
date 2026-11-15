# manufacturer-model

A queryable model of one manufacturer for LLM agents. It is built from the company's exports (production, orders, deliveries, suppliers, materials, purchase orders), kept up to date as new data arrives, and served to an agent as MCP tools. Things that change, like a material's supplier or cost, keep their old values with dates, so a question about a past day gets that day's answer.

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
