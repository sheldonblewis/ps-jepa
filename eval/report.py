import collections
import json
import sys
from pathlib import Path

from eval.run import cost

ARMS = ["twin", "raw", "hybrid"]
TYPES = ["lookup", "ranking", "capacity", "decision", "consistency", "persistence", "off-model"]


def load(d):
    rows = []
    for p in sorted(d.glob("*.jsonl")):
        rows += [json.loads(line) for line in p.open()]
    return rows


def main(d):
    d = Path(d)
    model = json.loads(next(d.glob("*summary.json")).read_text())["model"]
    rows = load(d)
    cell = collections.defaultdict(list)
    for r in rows:
        cell[(r["type"], r["arm"])].append(r)

    lines = [
        f"model: {model}",
        "",
        "| question type | arm | correct | tool calls / session | $ / session | seconds / session |",
        "|---|---|---|---|---|---|",
    ]
    for t in TYPES:
        for a in ARMS:
            rs = cell.get((t, a))
            if not rs:
                continue
            graded = [r for r in rs if r["expect_kind"] != "recorded"]
            ok = sum(r["correct"] for r in graded)
            lines.append(
                f"| {t} | {a} | {ok}/{len(graded)} | {sum(len(r['tool_calls']) for r in rs) / len(rs):.1f} | "
                f"{sum(cost(model, r['usage']) for r in rs) / len(rs):.3f} | "
                f"{sum(r['seconds'] for r in rs) / len(rs):.0f} |"
            )
    lines += [
        "",
        "| arm | sessions | correct (graded answers) | recorded | total $ | $ / session | seconds / session |",
        "|---|---|---|---|---|---|---|",
    ]
    for a in ARMS:
        rs = [r for r in rows if r["arm"] == a]
        if not rs:
            continue
        graded = [r for r in rs if r["expect_kind"] != "recorded"]
        rec = [r for r in rs if r["expect_kind"] == "recorded"]
        usd = sum(cost(model, r["usage"]) for r in rs)
        lines.append(
            f"| {a} | {len(rs)} | {sum(r['correct'] for r in graded)}/{len(graded)} | "
            f"{sum(r['correct'] for r in rec)}/{len(rec)} | {usd:.2f} | {usd / len(rs):.3f} | "
            f"{sum(r['seconds'] for r in rs) / len(rs):.0f} |"
        )
    mix = collections.Counter(
        c["name"] for r in rows if r["arm"] == "hybrid" and r["type"] == "decision" for c in r["tool_calls"]
    )
    sql = sum(v for k, v in mix.items() if k in ("list_tables", "describe_table", "run_sql"))
    lines += ["", f"hybrid on decision questions: {sum(mix.values())} tool calls, {sql} of them sql"]
    (d / "tables.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    figure(cell, model, d)


def figure(cell, model, d):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    plt.rcParams.update(
        {
            "figure.dpi": 140,
            "font.size": 9,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.grid": True,
            "grid.alpha": 0.25,
            "legend.frameon": False,
        }
    )
    col = {"twin": "#1f3a5f", "raw": "#c9a46c", "hybrid": "#8fb39a"}
    fig, ax = plt.subplots(figsize=(7.5, 3.2))
    x = np.arange(len(TYPES))
    for j, a in enumerate(ARMS):
        vals = [np.mean([cost(model, r["usage"]) for r in cell[(t, a)]]) if cell.get((t, a)) else np.nan for t in TYPES]
        ax.bar(x + (j - 1) * 0.27, vals, 0.27, color=col[a], label=a)
        for xi, t in zip(x, TYPES, strict=True):
            rs = [r for r in cell.get((t, a), []) if r["expect_kind"] != "recorded"]
            if rs and sum(r["correct"] for r in rs) < len(rs):
                ax.text(
                    xi + (j - 1) * 0.27,
                    0.004,
                    f"{sum(r['correct'] for r in rs)}/{len(rs)}",
                    ha="center",
                    fontsize=6.5,
                    color="white",
                    rotation=90,
                    va="bottom",
                )
    ax.set_xticks(x, TYPES)
    ax.set_ylabel("$ per question (opus, medium effort)")
    ax.set_title("cost per question by type; every bar is fully correct unless marked")
    ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(d / "cost_by_type.png")
    plt.close(fig)


if __name__ == "__main__":
    main(sys.argv[1])
