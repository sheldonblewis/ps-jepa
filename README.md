# manufacturer-model

A persistent model of a manufacturer that LLMs query and update through tools, and an eval of whether that access beats the same data in raw form.

- `mm/ingest_supplygraph.py` - source data -> canonical records (the only dataset-specific code)
- `mm/twin.py` - the model: SQLite state, inferred assumptions with their basis, projections, append-only event log
- `mm/tools.py` - tool surfaces: `twin` (the model) vs `raw` (read-only SQL over source tables + free-text log)
- `mm/handbook.py` - company definitions shared by both arms
- `eval/answer_key.py` - ground truth computed from raw data, independently of the twin
- `eval/questions.py` - 32 cases: lookups, rankings, capacity, order decisions, consistency pairs, multi-user persistence chains
- `eval/run.py` - runner; `--dry-run` uses a scripted stand-in model

```
.venv/bin/python -m mm.build
.venv/bin/python -m eval.questions
.venv/bin/python -m eval.run --dry-run
ANTHROPIC_API_KEY=... .venv/bin/python -m eval.run --arms twin raw
```

Data: SupplyGraph (Wasi et al., 2024, arXiv:2401.15299), LGPL-2.1, in `data/raw/supplygraph/`.
