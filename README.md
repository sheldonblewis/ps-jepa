# PS-JEPA

https://www.sheldon-lewis.com/research/persistent-world-state

Every entity (a supplier, a material, a machine, an order) has one row in the state, holding a status set by rule and a learned latent. Streams write events into it and any number of language models read it.

```
pip install -e '.[dev]'
pytest
python -m psjepa.train --out runs/psjepa.pt
python -m psjepa.evaluate runs/psjepa.pt
```

`train` fits the model to a simulated supply side and prints the loss on the last fifth of the history, which it never trains on. `evaluate` fits linear readouts on the trained latents and scores them after the split against baselines: a supplier's hidden backlog now and 1, 7, 21 and 60 days ahead, and whether a new order will arrive late.

| file | contents |
|---|---|
| `schema.py` | entity types, statuses, transition rules |
| `graph.py` | entities and the links between them |
| `state.py` | the state table, snapshots, transition counts |
| `model.py` | event encoder, predictor, loss |
| `tokens.py` | entity tokens and LoRA adapters |
| `train.py` | training loop, held-out loss, checkpoints |
| `evaluate.py` | readouts and baselines |
| `sim.py` | simulated suppliers with hidden backlogs |
