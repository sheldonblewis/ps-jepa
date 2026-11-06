# manufacturer-model

A persistent model of a manufacturer that LLMs query and update through tools, plus an eval of whether that access beats giving the model the same data in raw form.

**Result, in one line:** on questions the model was built for, Claude got every answer right either way. The model-backed agent did it at **~¼ of the cost and ~⅓ of the time**. It couldn't answer questions outside the model, and said so instead of guessing. Giving the agent both the model and raw SQL covered everything at about half the raw cost.

## The question

Should a company's operational logic live in a maintained model that an AI queries? Or should the AI re-derive that logic from raw tables every time someone asks?

Both setups give Claude the same data and the same written company definitions (`mm/handbook.py`). Only the access differs:

| arm | tools |
|---|---|
| **twin** | 8 tools over the model: positions, group capacity and load, day-by-day projections, and a shared decision log |
| **raw** | read-only SQL over the source tables as delivered, plus a shared free-text log |
| **hybrid** | both: the twin's tools plus read-only SQL. Decisions are logged in the twin |

The data is [SupplyGraph](https://arxiv.org/abs/2401.15299): real daily production, factory issue, delivery and sales-order data for about 40 products at an FMCG manufacturer in Bangladesh, Jan–Aug 2023.

## The questions

38 cases, written as different people at the company. Answers are computed from the raw tables, independently of the twin (`eval/answer_key.py`), and graded automatically.

| type | n | example |
|---|---|---|
| lookup | 8 | How many units of SOS001L12P are available after covering open orders? |
| ranking | 4 | In group A, which SKU has the lowest days of cover? |
| capacity | 4 | How much spare capacity does group A have, in tons per day? |
| decision | 8 | A distributor wants 174,530 extra units of SOS001L12P within 7 days. Can we take it without going short? |
| consistency | 4 | The same decision, reworded by someone else. Both answers must agree |
| persistence | 4 chains | One person records an order or downtime. A different person's later question must reflect it |
| off-model | 6 | Questions the twin has no tool for: point history, monthly totals, plant mapping, idle days, demand growth |

## Results (Claude Opus 5.5, medium effort, one run per case)

| arm | sessions | correct | decisions recorded | $ / question | seconds / question | tool calls / question |
|---|---|---|---|---|---|---|
| twin | 43 | 32/38 (all 32 in-model, 0/6 off-model) | 5/5 | **0.032** | **9** | 3.2 |
| raw | 43 | 38/38 | 5/5 | 0.111 | 31 | 8.0 |
| hybrid* | 14 | 14/14 | – | 0.053 | 17 | 4.9 |

*The hybrid arm ran only the decision and off-model cases.

Every consistency pair agreed, and every persistence chain was answered correctly, in both the twin and raw arms.

![cost by question type](results/2026-11-06-opus-medium/cost_by_type.png)

Per-type numbers are in [`results/2026-11-06-opus-medium/tables.md`](results/2026-11-06-opus-medium/tables.md), and every session's answer, tool calls and token usage is in the `.jsonl` files next to it.

### What it shows

1. **There was no quality gap on in-model questions.** With exact written definitions, Opus re-derived every number correctly in SQL, including decisions, consistency and persistence through a free-text log.
2. **The twin's advantage is efficiency, and it grows with difficulty.** The raw arm costs 2.8× more on lookups but 4–6× more on rankings, capacity, decisions and consistency. That's where it runs 10–11 SQL calls to rebuild the company's logic, against about 3 tool calls for the twin.
3. **The twin fails safely.** On all six off-model questions it answered "unknown", explained the data wasn't reachable through its tools, and said where to find it. It never guessed. One answer declined to estimate from 28-day averages "because that number would be wrong".
4. **Giving the agent both loses nothing.** On decisions the hybrid made 38 tool calls, none of them SQL. It used the twin when the twin fit, at 1.3× the twin's cost and 3.4× cheaper than raw. On off-model questions it went straight to SQL and got 6/6.

### Caveats

- **The raw arm is a best case.** It was given exact definitions of every metric. Most companies don't have those written down; there, the twin carries the logic and raw SQL has to guess it.
- **Each case ran once.** The cost and speed gaps appear in every session. "No quality gap" is what happened in 38 cases, not a guarantee.
- **One model at one effort level.** A weaker model or lower effort would probably widen the gap in the twin's favour; that's untested.
- **Point estimates only.** Capacity is inferred as the 95th percentile of output, and projections assume the last 28 days continue. Borderline feasibility answers are less certain than they look.

## Next steps

- Re-run the raw arm **without** the handbook, which is the realistic case where definitions aren't written down.
- Repeat cases to measure answer stability, and run a smaller model to see whether the twin closes the gap.
- Return ranges or sensitivities from `project`, rather than a single yes or no.
- Let logged decisions be corrected or cancelled; the event log is append-only today.

## Code

- `mm/ingest_supplygraph.py`: source data → canonical records. This is the only dataset-specific code
- `mm/twin.py`: the model. SQLite state, inferred assumptions with their basis, projections, an append-only event log
- `mm/tools.py`: tool surfaces for the `twin`, `raw` and `hybrid` arms
- `mm/handbook.py`: company definitions shared by every arm
- `eval/answer_key.py`: ground truth computed from raw data, independently of the twin
- `eval/questions.py`: the 38 cases
- `eval/run.py`: the runner. `--dry-run` uses a scripted stand-in model
- `eval/report.py`: tables and the figure from an archived run

```
.venv/bin/python -m mm.build
.venv/bin/python -m eval.questions
.venv/bin/python -m eval.run --dry-run
.venv/bin/python -m eval.run --arms twin raw --effort medium          # needs ANTHROPIC_API_KEY
.venv/bin/python -m eval.run --arms hybrid --effort medium --cases <decision and off-model ids>
.venv/bin/python -m eval.report results/2026-11-06-opus-medium
```

The full run cost $6.92 (twin $1.39, raw $4.79, hybrid $0.74).

Data: SupplyGraph (Wasi et al., 2024, arXiv:2401.15299), LGPL-2.1, in `data/raw/supplygraph/`.
