# manufacturer-model

A persistent model of a manufacturer that an LLM queries and updates through tools, and an eval of whether that beats giving the LLM the same data as raw tables.

The model holds stock, backlog, capacity and a shared decision log. It answers "can we take this order?" with a day-by-day projection, and "how sure are we?" with a Monte Carlo simulation over recent days. With supply data it also holds suppliers, materials and purchase orders, and answers "this supplier is two weeks late: what runs short, and when?"

## Result

Claude Opus 5.5, medium effort, 38 cases, one run each. Data: [SupplyGraph](https://arxiv.org/abs/2401.15299), daily flows for 41 products at an FMCG manufacturer.

| arm | tools | correct | $ / question | s / question | tool calls |
|---|---|---|---|---|---|
| twin | 8 tools over the model | 32/32 in-model, 0/6 off-model | 0.032 | 9 | 3.2 |
| raw | read-only SQL over the source tables | 38/38 | 0.111 | 31 | 8.0 |
| hybrid | both (decision and off-model cases only) | 14/14 | 0.053 | 17 | 4.9 |

Every arm gets the same written definitions (`mm/handbook.py`), so only the access differs.

- **No quality gap on questions the model covers.** Given exact definitions, Opus re-derived every number in SQL.
- **The twin is 3.5x cheaper and faster, and the gap grows with difficulty**: 2.8x on lookups, 4-6x on capacity and order decisions.
- **The twin fails safely.** On all six questions outside its tools it answered "unknown" and said where the data was.
- **Giving the agent both costs little.** The hybrid used the twin whenever it fit (38 tool calls on decisions, none of them SQL) and SQL otherwise.

![cost by question type](results/2026-11-06-opus-medium/cost_by_type.png)

Per-type tables and every session's answer, tool calls and token usage are in [`results/2026-11-06-opus-medium`](results/2026-11-06-opus-medium).

### Limits of the result

- The raw arm was handed exact definitions of every metric. Where those aren't written down, raw SQL has to guess them. That case is untested and is the most useful next run.
- One run per case, one model, one effort level.
- The archived run predates the storage rewrite below. The tool surface and definitions are unchanged, and the outputs agree to within rounding; `simulate` is not yet part of the eval.

## Scale

No query reads a SKU's history. Running totals and running minima are kept per SKU and updated in place when a day is appended, so read latency is flat in the number of rows.

| flow rows | build | size | position | group | project | simulate (2,000 paths) | append a day |
|---|---|---|---|---|---|---|---|
| 8,840 | 0.1 s | <1 MB | 0.08 ms | 1.2 ms | 0.7 ms | 3.8 ms | 4 ms |
| 547,500 | 4.6 s | 23 MB | 0.08 ms | 7.7 ms | 3.3 ms | 5.4 ms | 37 ms |
| 2,190,000 | 18 s | 92 MB | 0.25 ms | 10 ms | 4.6 ms | 7.5 ms | 258 ms |
| 7,300,000 | 69 s | 305 MB | 0.09 ms | 7.3 ms | 2.7 ms | 6.1 ms | 466 ms |

Synthetic data (`mm/synth.py`), 250 SKUs per group, median of 50 calls, M4 laptop. Appending a day is linear in the number of SKUs. Reproduce with `python -m mm.bench`.

## Supply

`mm/upstream.py` adds suppliers, bought materials, what each product needs, and purchase orders. Material stock is not stored: it is opening stock plus receipts minus what production has used, so appending a day of output draws materials down with no second write.

`mm/paint.py` builds a paint manufacturer to exercise it.

| | source |
|---|---|
| 198 parts, 48 manufacturing steps, 25 products; costs, lead times, demand levels | a paint company's supply chain, mapped by Willems (2008) |
| how far each supplier's deliveries stray from its usual lead time | 237 material vendors of a paints multinational, BPI Challenge 2019 |
| daily orders, output, purchases and receipts | simulated from reorder and stock-target policies |

Two years of it gives 10,622 purchase orders, 45% of them late. Delaying one packaging supplier by 14 days:

```
>>> twin.supplier_delay("vendorID_0103", 14)
materials_running_out   Part_0189 on day 14, Part_0017 on day 15, three more by day 18
products_affected       Retail_0022 short on day 46 (day 57 without the delay)
                        Retail_0014 short on day 57 (not short without it)
                        output lost on others, absorbed by stock
```

The what-if steps the whole company forward a day at a time and takes 3 ms. Open orders arrive when promised; orders not yet placed keep pace with use but cannot arrive sooner than the lead time; a short material is shared between the products that use it. `capital()` reports money tied up in materials, finished goods and open orders.

The simulated history is not evidence about any real company, and this layer is not yet part of the eval.

## Design

- **`mm/store.py`**: SQLite schema, bulk build and `append_day`. Flows are staged and loaded in key order; balances come from one windowed pass. A test checks that appending days gives the same model as rebuilding from the full history.
- **`mm/twin.py`**: positions, group capacity and load, `project`, `simulate`, and an append-only event log. Projection and simulation share one definition (`Plan`), evaluated on average rates or on sampled paths.
- **Inferred values carry their basis.** Opening balances and capacity aren't in the data; each is stored with the rule that produced it.
- **`mm/ingest_supplygraph.py`** is the only code specific to SupplyGraph. It emits canonical records; `mm/synth.py` and `mm/paint.py` emit the same type.
- **`eval/answer_key.py`** is a second implementation of the definitions, on the raw tables, sharing no code with `mm`. Tests assert the two agree.
- **`eval/run.py`** gives each case a private copy of the database. Sessions within a case share nothing but that database, which is what the persistence cases test.

Not production-grade yet: one SQLite file with a single writer, one site, no corrections to logged decisions, and the scale test is synthetic.

## Run

```
pip install -e '.[dev]'
pytest
python -m mm.build                    # twin and raw databases from the SupplyGraph files
python -m eval.questions              # cases and expected answers
python -m eval.run --dry-run          # offline, with a scripted stand-in for the model
python -m eval.run --arms twin raw    # needs ANTHROPIC_API_KEY; the archived run cost $6.92
python -m eval.report results/2026-11-06-opus-medium
python -m mm.bench
python -m mm.paint build/paint.db     # the paint manufacturer, with suppliers and materials
```

Data: SupplyGraph (Wasi et al., 2024), LGPL-2.1, in `data/raw/supplygraph/`. Reference tables from Willems (2008) and BPI Challenge 2019 (CC BY 4.0) in [`data/reference`](data/reference).
