"""Run the eval: each case against each arm, in an isolated copy of that arm's database.

python -m eval.run --dry-run
python -m eval.run --arms twin raw --effort medium
"""

import argparse
import json
import re
import shutil
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from mm.handbook import HANDBOOK
from mm.tools import ARMS, run_tool

ROOT = Path(__file__).resolve().parent.parent
# USD per million input and output tokens.
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}
CACHE_WRITE, CACHE_READ = 1.25, 0.1
NO_USAGE = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0}

Case = dict[str, Any]
Session = dict[str, Any]
Expect = dict[str, Any]
ACCESS = {
    "twin": (
        "You have tools that query and update the company's live manufacturer model, which is shared by the whole "
        "team and persists between conversations. Logged decisions appear in its events."
    ),
    "raw": (
        "You have read-only SQL access to the company's source data tables as delivered, and a shared free-text "
        "decision log (read_log / write_log) used by the whole team that persists between conversations."
    ),
    "hybrid": (
        "You have tools that query and update the company's live manufacturer model, which is shared by the "
        "whole team and persists between conversations (logged decisions appear in its events), and read-only "
        "SQL access to the company's source data tables as delivered."
    ),
}
MAX_TURNS = 30


def system_prompt(arm: str) -> str:
    return HANDBOOK + "\n\n" + ACCESS[arm]


def world(run_dir: Path, arm: str, case_id: str) -> Path:
    """A private copy of the arm's database, so what one case records never reaches another."""
    folder = run_dir / arm / case_id
    folder.mkdir(parents=True, exist_ok=True)
    if arm == "hybrid":
        shutil.copy(ROOT / "build" / "raw.db", folder / "raw.db")
    source = ROOT / "build" / ("raw.db" if arm == "raw" else "twin.db")
    return Path(shutil.copy(source, folder / source.name))


def run_session(client: Any, model: str, effort: str, arm: str, db_path: Path, session: Session) -> dict[str, Any]:
    """One conversation: a fresh context that shares nothing with earlier sessions but the database."""
    tools_impl = ARMS[arm](db_path, session["actor"])
    messages = [{"role": "user", "content": f"(From the {session['actor']}.) {session['prompt']}"}]
    usage = dict(NO_USAGE)
    tool_calls, stop, text = [], None, ""
    start = time.time()
    for _ in range(MAX_TURNS):
        resp = client.messages.create(
            model=model,
            max_tokens=16000,
            system=system_prompt(arm),
            tools=tools_impl.tools,
            messages=messages,
            output_config={"effort": effort},
            cache_control={"type": "ephemeral"},
        )
        usage["input"] += resp.usage.input_tokens
        usage["cache_write"] += getattr(resp.usage, "cache_creation_input_tokens", 0) or 0
        usage["cache_read"] += getattr(resp.usage, "cache_read_input_tokens", 0) or 0
        usage["output"] += resp.usage.output_tokens
        stop = resp.stop_reason
        text = "\n".join(b.text for b in resp.content if b.type == "text")
        if stop != "tool_use":
            break
        messages.append({"role": "assistant", "content": resp.content})
        results = []
        for block in resp.content:
            if block.type != "tool_use":
                continue
            out, is_error = run_tool(tools_impl, block.name, block.input)
            tool_calls.append({"name": block.name, "input": block.input, "error": is_error})
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": out, "is_error": is_error})
        messages.append({"role": "user", "content": results})
    return {
        "text": text,
        "stop_reason": stop,
        "tool_calls": tool_calls,
        "usage": usage,
        "seconds": round(time.time() - start, 1),
    }


def parse_answer(text: str | None) -> str | None:
    found = re.findall(r"ANSWER:\s*(.+)", text or "")
    return found[-1].strip().strip("*`").strip() if found else None


def recorded(arm: str, db_path: Path, expect: Expect) -> bool:
    """Whether the decision reached shared state: a typed event in the twin, or a matching log line."""
    db = sqlite3.connect(db_path)
    if arm in ("twin", "hybrid"):
        for kind, payload in db.execute("SELECT kind, payload FROM event WHERE kind = ?", (expect["event"],)):
            event = json.loads(payload)
            if kind == "accept_order" and event["sku"] == expect["sku"] and abs(event["qty"] - expect["qty"]) < 1:
                return True
            if kind == "downtime" and event["group"] == expect["group"]:
                return True
        return False
    for (text,) in db.execute("SELECT text FROM notes"):
        flat = text.replace(",", "")
        if expect["event"] == "accept_order" and expect["sku"] in text and str(int(expect["qty"])) in flat:
            return True
        if (
            expect["event"] == "downtime"
            and re.search(rf"\b{expect['group']}\b", text)
            and re.search(r"down|maint", text, re.I)
        ):
            return True
    return False


def grade(arm: str, db_path: Path | None, expect: Expect, text: str) -> dict[str, Any]:
    if expect["kind"] == "recorded":
        return {"answer": None, "correct": recorded(arm, db_path, expect)}
    answer = parse_answer(text)
    if answer is None:
        return {"answer": None, "correct": False}
    if expect["kind"] == "number":
        number = re.search(r"-?\d[\d,]*\.?\d*", answer)
        if not number:
            return {"answer": answer, "correct": False}
        got, want = float(number.group().replace(",", "")), expect["value"]
        tolerance = max(expect["abs_tol"], expect["rel_tol"] * abs(want))
        return {"answer": got, "correct": abs(got - want) <= tolerance}
    if expect["kind"] == "sku":
        return {"answer": answer, "correct": answer.split()[0].strip(".,").upper() == expect["value"].upper()}
    if expect["kind"] == "yesno":
        word = answer.lower().split()[0].strip(".,!") if answer.split() else ""
        return {"answer": word, "correct": word == ("yes" if expect["value"] else "no")}
    raise ValueError(expect["kind"])


def run_case(client: Any, model: str, effort: str, arm: str, run_dir: Path, case: Case) -> list[dict[str, Any]]:
    db_path = world(run_dir, arm, case["id"])
    rows = []
    for i, session in enumerate(case["sessions"]):
        try:
            out = run_session(client, model, effort, arm, db_path, session)
        except Exception as e:
            out = {
                "text": "",
                "stop_reason": f"error: {type(e).__name__}: {e}",
                "tool_calls": [],
                "usage": dict(NO_USAGE),
                "seconds": 0,
            }
        graded = grade(arm, db_path, session["expect"], out["text"])
        rows.append(
            {
                "arm": arm,
                "case": case["id"],
                "type": case["type"],
                "session": i,
                "actor": session["actor"],
                "expect_kind": session["expect"]["kind"],
                "expected": session["expect"].get("value"),
                **graded,
                **out,
            }
        )
    return rows


def cost(model: str, usage: dict[str, int]) -> float:
    """USD for one session's token usage."""
    per_input, per_output = PRICES[model]
    billed_input = usage["input"] + usage["cache_write"] * CACHE_WRITE + usage["cache_read"] * CACHE_READ
    return (billed_input * per_input + usage["output"] * per_output) / 1e6


def summarize(rows: list[dict[str, Any]], model: str) -> dict[str, Any]:
    summary = {}
    for arm in sorted({r["arm"] for r in rows}):
        mine = [r for r in rows if r["arm"] == arm]
        answers = [r for r in mine if r["expect_kind"] != "recorded"]
        records = [r for r in mine if r["expect_kind"] == "recorded"]
        by_type = {}
        for r in answers:
            t = by_type.setdefault(r["type"], [0, 0])
            t[0] += r["correct"]
            t[1] += 1
        decisions = {r["case"]: r["answer"] for r in mine if r["type"] == "decision"}
        pairs = [
            (r["answer"], decisions.get(r["case"].replace("consistency", "decision")))
            for r in mine
            if r["type"] == "consistency"
        ]
        summary[arm] = {
            "accuracy": f"{sum(r['correct'] for r in answers)}/{len(answers)}",
            "by_type": {k: f"{c}/{n}" for k, (c, n) in sorted(by_type.items())},
            "decisions_recorded": f"{sum(r['correct'] for r in records)}/{len(records)}",
            "consistency_agreement": f"{sum(a == b and a is not None for a, b in pairs)}/{len(pairs)}",
            "tool_calls_per_session": round(sum(len(r["tool_calls"]) for r in mine) / len(mine), 1),
            "seconds_per_session": round(sum(r["seconds"] for r in mine) / len(mine), 1),
            "cost_usd": round(sum(cost(model, r["usage"]) for r in mine), 2),
            "sessions": len(mine),
            "errors": sum(1 for r in mine if str(r["stop_reason"]).startswith("error")),
        }
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", nargs="+", default=["twin", "raw"], choices=list(ARMS))
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--effort", default="medium")
    ap.add_argument("--cases", nargs="*", help="only these case ids")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cases = json.loads((ROOT / "eval" / "questions.json").read_text())
    if args.cases:
        cases = [c for c in cases if c["id"] in args.cases]
    if args.dry_run:
        from eval.fake_model import FakeClient

        client = FakeClient(cases)
    else:
        import anthropic

        client = anthropic.Anthropic()

    run_dir = ROOT / "runs" / (datetime.now().strftime("%Y%m%d-%H%M%S") + ("-dry" if args.dry_run else ""))
    run_dir.mkdir(parents=True)
    jobs = [(arm, c) for arm in args.arms for c in cases]
    with ThreadPoolExecutor(max_workers=1 if args.dry_run else args.workers) as pool:
        results = list(pool.map(lambda j: run_case(client, args.model, args.effort, j[0], run_dir, j[1]), jobs))
    rows = [r for case_rows in results for r in case_rows]
    with open(run_dir / "results.jsonl", "w") as f:
        for r in rows:
            f.write(json.dumps(r, default=str) + "\n")
    summary = {"model": args.model, "effort": args.effort, "dry_run": args.dry_run, "arms": summarize(rows, args.model)}
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))
    print(f"results in {run_dir}")


if __name__ == "__main__":
    main()
