"""Tables and the cost figure for an archived run.

python -m eval.report results/2026-11-06-opus-medium
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from eval.run import cost
from mm.tools import SQL_TOOLS

ARMS = ["twin", "raw", "hybrid"]
TYPES = ["lookup", "ranking", "capacity", "decision", "consistency", "persistence", "off-model"]
COLORS = {"twin": "#1f3a5f", "raw": "#c9a46c", "hybrid": "#8fb39a"}
BAR_WIDTH = 0.27

Row = dict[str, Any]


def load(run_dir: Path) -> list[Row]:
    return [json.loads(line) for path in sorted(run_dir.glob("*.jsonl")) for line in path.open()]


def graded(rows: list[Row]) -> list[Row]:
    """Sessions that end in an answer, as opposed to ones that only record a decision."""
    return [r for r in rows if r["expect_kind"] != "recorded"]


def score(rows: list[Row]) -> str:
    return f"{sum(r['correct'] for r in rows)}/{len(rows)}"


def tables(rows: list[Row], model: str) -> list[str]:
    by_cell = defaultdict(list)
    for r in rows:
        by_cell[r["type"], r["arm"]].append(r)

    lines = [
        f"model: {model}",
        "",
        "| question type | arm | correct | tool calls / session | $ / session | seconds / session |",
        "|---|---|---|---|---|---|",
    ]
    for kind in TYPES:
        for arm in ARMS:
            if cell := by_cell.get((kind, arm)):
                lines.append(
                    f"| {kind} | {arm} | {score(graded(cell))} | {mean(len(r['tool_calls']) for r in cell):.1f} | "
                    f"{mean(cost(model, r['usage']) for r in cell):.3f} | {mean(r['seconds'] for r in cell):.0f} |"
                )

    lines += [
        "",
        "| arm | sessions | correct (graded answers) | recorded | total $ | $ / session | seconds / session |",
        "|---|---|---|---|---|---|---|",
    ]
    for arm in ARMS:
        if mine := [r for r in rows if r["arm"] == arm]:
            recorded = [r for r in mine if r["expect_kind"] == "recorded"]
            dollars = sum(cost(model, r["usage"]) for r in mine)
            lines.append(
                f"| {arm} | {len(mine)} | {score(graded(mine))} | {score(recorded)} | {dollars:.2f} | "
                f"{dollars / len(mine):.3f} | {mean(r['seconds'] for r in mine):.0f} |"
            )

    calls = Counter(
        call["name"] for r in rows if r["arm"] == "hybrid" and r["type"] == "decision" for call in r["tool_calls"]
    )
    sql = sum(n for name, n in calls.items() if name in SQL_TOOLS)
    lines += ["", f"hybrid on decision questions: {calls.total()} tool calls, {sql} of them sql"]
    return lines


def figure(rows: list[Row], model: str, path: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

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
    fig, ax = plt.subplots(figsize=(7.5, 3.2))
    for offset, arm in enumerate(ARMS, start=-1):
        for x, kind in enumerate(TYPES):
            cell = [r for r in rows if r["arm"] == arm and r["type"] == kind]
            if not cell:
                continue
            at = x + offset * BAR_WIDTH
            ax.bar(at, mean(cost(model, r["usage"]) for r in cell), BAR_WIDTH, color=COLORS[arm])
            answers = graded(cell)
            if answers and not all(r["correct"] for r in answers):
                ax.text(at, 0.004, score(answers), ha="center", va="bottom", fontsize=6.5, color="white", rotation=90)
        ax.bar(0, 0, color=COLORS[arm], label=arm)
    ax.set_xticks(range(len(TYPES)), TYPES)
    ax.set_ylabel("$ per question (opus, medium effort)")
    ax.set_title("cost per question by type; every bar is fully correct unless marked")
    ax.legend(fontsize=7)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main(run_dir: Path) -> None:
    model = json.loads(next(run_dir.glob("*summary.json")).read_text())["model"]
    rows = load(run_dir)
    lines = tables(rows, model)
    (run_dir / "tables.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    figure(rows, model, run_dir / "cost_by_type.png")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
