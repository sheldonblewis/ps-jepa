# manufacturer-model

A persistent model of one manufacturer, built from its operational data, kept current as new data arrives, and queried by an LLM through tools. Plus an eval of whether that beats giving the LLM the same data as raw tables.

The model holds stock, backlog, capacity, suppliers, materials, purchase orders and a shared decision log: the present in full, and the past in the form later decisions need. It answers questions like:

- "Can we take this order?" with a day-by-day projection.
- "How sure are we?" with a Monte Carlo simulation over recent days.
- "This supplier is two weeks late: what runs short, and when?" by stepping the whole company forward.
- "Who supplied this in March, at what cost, and where was our money then?" from dated facts and monthly summaries.

## Use

```
python -m mm build  exports/ twin.db     # first load, from a directory of CSV exports
python -m mm update exports/ twin.db     # apply whatever is new; safe to run on a schedule
python -m mm restate exports/ twin.db --from 2024-11-01   # re-read days the source has corrected
python -m mm serve  twin.db              # tools for any MCP client
python -m mm ui     twin.db              # tables and charts, at http://127.0.0.1:8321
```

- **Build.** `mm/tables.py` reads six tables (products, flows, suppliers, materials, bill of materials, purchase orders); only the first two are required. A `mapping.toml` renames an export's own files and columns, and bad rows are reported by file and line. Flows can be one file or a folder of daily files.
- **Update.** `mm/sync.py` applies only what the twin hasn't seen: new days, new products and materials, new orders, deliveries of open orders, and facts that changed. It reads only the days after the twin's last, so a folder of daily files costs one file per run. The update is one transaction: it lands whole or not at all. Running it twice changes nothing, and a test checks that building from 120 days and updating to 200 gives the same database as building from 200.
- **Restate.** Back-dated corrections are not picked up by `update`, which never revises a recorded day. `restate` re-reads a range of days, replaces the ones that changed, and recomputes balances, group output and monthly summaries from there. A test checks that building and then restating gives the same database as building from the corrected data.
- **Serve.** `mm/serve.py` exposes 20 tools over MCP: positions today or on a past day, projections, simulation, supplier what-ifs, money tied up, history, what changed, search by partial name, logged decisions, and read-only SQL for whatever the tools don't cover.
- **Look.** `mm/dashboard.py` serves one read-only page of tables and charts over the same methods the tools use.

## Time

A model that stores one value per fact treats whatever it saw last as always having been true. This one doesn't.

- **Facts that change keep their past.** A material's supplier, cost and lead time, a recipe quantity, and a product's group each have one current value; when an update brings a different one, the old value moves to `superseded` with the first and last day it held and the moment the twin learned of the change.
- **A change applies from then on.** A new recipe quantity freezes what the old one used, so material stock is not restated. A purchase order keeps the supplier it was placed with, so a switch leaves the old supplier's record and open orders intact.
- **The past is summarised by month.** One row per product, material and supplier per month, plus the spells when a material had less than a day's use on hand. Running totals at each month end make any past day recoverable from that month's flows alone, so `position(sku, as_of=...)` is exact without scanning history.
- **Money over time.** Materials, finished goods and open orders at each month end, split by supplier and product group.
- **Decisions have a lifecycle.** An accepted order counts in the backlog from the day it is logged until it is closed as booked or cancelled, and a past day sees only the orders open on that day.

The summaries are computed separately from the live balances, and a test checks that the latest month equals the live figures. One function builds a month, so the bulk build and the daily update cannot drift apart.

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
- The archived run predates the storage rewrite below. The tool surface and definitions are unchanged, and the outputs agree to within rounding; the eval covers the first 8 of the 20 tools, so `simulate` and the supply tools are untested by it.

## Scale

No query reads a SKU's history. Running totals and running minima are kept per SKU and updated in place when a day is appended, so read latency is flat in the number of rows.

| flow rows | build | size | position | group | project | simulate (2,000 paths) | append a day |
|---|---|---|---|---|---|---|---|
| 8,840 | <0.1 s | 1 MB | 0.02 ms | 0.3 ms | 0.2 ms | 1.0 ms | 1 ms |
| 547,500 | 2.5 s | 24 MB | 0.03 ms | 1.9 ms | 1.0 ms | 1.8 ms | 14 ms |
| 2,190,000 | 10 s | 96 MB | 0.03 ms | 1.9 ms | 1.0 ms | 1.8 ms | 96 ms |
| 7,300,000 | 35 s | 319 MB | 0.03 ms | 1.9 ms | 1.0 ms | 1.9 ms | 263 ms |

With suppliers, materials and purchase orders (`python -m mm.bench supply`):

| flow rows | purchase orders | materials | build | size | material | supplier | supplier delay | money tied up | position on a past day | daily update |
|---|---|---|---|---|---|---|---|---|---|---|
| 547,500 | 146,353 | 2,000 | 6 s | 53 MB | <0.1 ms | 2.3 ms | 34 ms | 12 ms | 0.04 ms | 0.3 s |
| 2,190,000 | 585,434 | 8,000 | 25 s | 211 MB | <0.1 ms | 7.4 ms | 141 ms | 50 ms | 0.04 ms | 1.4 s |
| 7,300,000 | 1,950,908 | 20,000 | 89 s | 704 MB | 0.1 ms | 19 ms | 379 ms | 138 ms | 0.05 ms | 4.4 s |

Synthetic data (`mm/synth.py`), 250 SKUs per group and 40 materials per supplier, median of 50 calls, M4 laptop. Build and append include the monthly summaries. The daily update appends a day and re-reads the whole order book, as a full export would deliver it. Supplier delay and money tied up cover the whole company, so they grow with it; the rest do not. Reproduce with `python -m mm.bench` and `python -m mm.bench supply`.

## Supply

`mm/upstream.py` adds suppliers, bought materials, what each product needs, and purchase orders. Material stock is not stored: it is opening stock plus receipts minus what production has used, so appending a day of output draws materials down with no second write.

`mm/paint.py` writes a paint manufacturer as CSV exports to exercise the whole path.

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

The simulated history is not evidence about any real company.

## Design

- **`mm/records.py`**: the records every source is reduced to. `mm/tables.py`, `mm/ingest_supplygraph.py`, `mm/synth.py` and `mm/paint.py` all emit them, and nothing downstream knows which it was.
- **`mm/database.py`**: opening a twin and the only way to write to it. Writes go through `transaction`, which nests as savepoints, so an update built from smaller steps is still atomic. Twins are in WAL mode, so the MCP server and dashboard keep reading while an update runs, and carry a schema version so code never reads a twin built for an older layout.
- **`mm/store.py`**: SQLite schema, bulk build, `append_day` and `restate`. Flows are staged and loaded in key order; balances come from one windowed pass. A test checks that appending days gives the same model as rebuilding from the full history.
- **`mm/history.py`**: superseded facts and monthly summaries. `mm/upstream.py`: suppliers, materials, recipes and orders.
- **`mm/twin.py`**: positions, group capacity and load, `project`, `simulate`, the supply and history questions, and an append-only event log shared by decisions and data updates. Projection and simulation share one definition (`mm/plan.py`), evaluated on average rates or on sampled paths.
- **Inferred values carry their basis.** Opening balances and capacity aren't in the data; each is stored with the rule that produced it.
- **`eval/answer_key.py`** is a second implementation of the definitions, on the raw tables, sharing no code with `mm`. Tests assert the two agree.
- **`eval/run.py`** gives each case a private copy of the database. Sessions within a case share nothing but that database, which is what the persistence cases test.

## Production

In place:

- **Writes are atomic and readers are never blocked.** An update or restatement lands whole or not at all, and the MCP server and dashboard keep answering from the last committed state while it runs.
- **Ingest is incremental.** A daily run reads one day's file, and a full re-export of the order book is applied in one set-based pass (about 2 million orders in a few seconds).
- **Corrections are first-class.** Back-dated changes go through `restate`, which leaves the twin as if it had been built from the corrected data.
- **Guardrails.** Foreign keys between products, materials, suppliers and orders; a schema version that refuses a twin built for an older layout; a 10-second limit on the read-only SQL tool; logged updates; CI on Python 3.12 and 3.13.

Not yet:

- **One company per file, one writer at a time.** That fits one company on one machine at the sizes above; it is not a multi-tenant service.
- **Exports, not a live ERP.** A real export is mapped with a config file, but no connector has been run against a live SAP or Odoo instance.
- **One site, one unit, one currency.** Stock isn't split by plant or warehouse.
- **Local only.** The MCP server runs over stdio with no authentication for remote use.
- **A change is dated to when the twin saw it**, not when it happened in the business, because exports don't say.
- **Tested on public and synthetic data**, not on one company's real books.

## Run

```
pip install -e '.[dev,serve]'
pytest

python -m mm.paint exports/paint      # the paint manufacturer, as CSV exports
python -m mm build exports/paint build/paint.db
python -m mm show build/paint.db
python -m mm ui build/paint.db

python -m mm.build                    # twin and raw databases from the SupplyGraph files
python -m eval.questions              # cases and expected answers
python -m eval.run --dry-run          # offline, with a scripted stand-in for the model
python -m eval.run --arms twin raw    # needs ANTHROPIC_API_KEY; the archived run cost $6.92
python -m eval.report results/2026-11-06-opus-medium
python -m mm.bench                    # add `supply` for the supply-side table
```

Data: SupplyGraph (Wasi et al., 2024), LGPL-2.1, in `data/raw/supplygraph/`. Reference tables from Willems (2008) and BPI Challenge 2019 (CC BY 4.0) in [`data/reference`](data/reference).
