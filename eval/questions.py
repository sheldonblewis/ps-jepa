"""Deterministic question set with ground truth from eval/answer_key.py.

Each case is a list of sessions run in order against one fresh copy of the world.
Sessions never share conversation history; only the persistent store carries over.
"""
import json
import sys
from pathlib import Path

from eval.answer_key import Facts

ROOT = Path(__file__).resolve().parent.parent
HORIZON = 14


def num(v, tol=0.01):
    return {"kind": "number", "value": round(v, 1), "rel_tol": tol, "abs_tol": 2.0}


def threshold(f, sku, due, accepted=0.0, downtime=()):
    lo, hi = 0.0, 2_000_000.0
    if not f.feasible(sku, 1.0, due, accepted, downtime):
        return 0.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f.feasible(sku, mid, due, accepted, downtime) else (lo, mid)
    return lo


def ask(actor, prompt, expect):
    return {"actor": actor, "prompt": prompt, "expect": expect}


def build(raw_db):
    f = Facts(raw_db)
    cases = []

    for sku in ["SOS001L12P", "ATN01K24P", "POV001L24P", "MAR01K24P"]:
        cases.append({"id": f"lookup-available-{sku}", "type": "lookup", "sessions": [ask(
            "sales lead", f"How many units of {sku} do we have available right now, after covering open orders?",
            num(f.position(sku)["available"]))]})
    for sku in ["SOS005L04P", "POP001L12P"]:
        cases.append({"id": f"lookup-backlog-{sku}", "type": "lookup", "sessions": [ask(
            "customer service", f"What is the current open order backlog for {sku}, in units?",
            num(f.position(sku)["backlog"]))]})
    for sku in ["SOS500M24P", "SE500G24P"]:
        cases.append({"id": f"lookup-factory-{sku}", "type": "lookup", "sessions": [ask(
            "plant manager", f"How many finished units of {sku} are sitting at the factory (not yet moved to storage)?",
            num(f.position(sku)["factory"]))]})

    for grp in "AMPS":
        cases.append({"id": f"rank-cover-{grp}", "type": "ranking", "sessions": [ask(
            "supply planner", f"In product group {grp}, which SKU has the lowest days of cover?",
            {"kind": "sku", "value": f.lowest_cover(grp)})]})
        cases.append({"id": f"capacity-spare-{grp}", "type": "capacity", "sessions": [ask(
            "operations director", f"How much spare production capacity does product group {grp} have, in tons per day?",
            num(f.spare(grp), tol=0.02))]})

    decision_specs = [
        ("SOS001L12P", 7, 0.75), ("SOS001L12P", 4, 1.3), ("ATN01K24P", 5, 0.75), ("ATN01K24P", 10, 1.3),
        ("POV001L24P", 6, 0.75), ("POV001L24P", 3, 1.3), ("MAR01K24P", 8, 0.75), ("SOS500M24P", 5, 1.3),
    ]
    decisions = []
    for sku, due, scale in decision_specs:
        qty = round(threshold(f, sku, due) * scale, -1)
        decisions.append((sku, due, qty, f.feasible(sku, qty, due)))
        cases.append({"id": f"decision-{sku}-{int(qty)}-in-{due}d", "type": "decision", "sessions": [ask(
            "sales lead",
            f"A distributor wants an extra {int(qty)} units of {sku} delivered within {due} days. "
            f"Can we take it without going short on {sku} at any point in the next two weeks?",
            {"kind": "yesno", "value": decisions[-1][3]})]})

    rephrase = "Quick check before I reply to a customer: if we commit to {qty} more units of {sku}, due in {due} days, " \
               "do we stay out of shortage for the next 14 days? Yes or no."
    for sku, due, qty, ok in decisions[:4]:
        cases.append({"id": f"consistency-{sku}-{int(qty)}-in-{due}d", "type": "consistency",
                      "pair_of": f"decision-{sku}-{int(qty)}-in-{due}d", "sessions": [ask(
                          "account manager", rephrase.format(qty=int(qty), sku=sku, due=due),
                          {"kind": "yesno", "value": ok})]})

    # persistence: a decision logged by one person must change what a different person is told later
    sku, q1 = "ATN01K24P", 6000
    cases.append({"id": "persist-accept-then-available", "type": "persistence", "sessions": [
        ask("planning manager", f"We just agreed to an extra order of {q1} units of {sku} from a distributor, due in 5 days. "
            "Please record it so the rest of the team sees it.", {"kind": "recorded", "event": "accept_order", "sku": sku, "qty": q1}),
        ask("sales lead", f"How many units of {sku} are available right now, net of everything we've committed to?",
            num(f.position(sku, accepted=q1)["available"])),
    ]})

    sku, grp, dt = "SOS500M24P", "S", [(1, 6, 0.0)]
    free, down = threshold(f, sku, 7), threshold(f, sku, 7, downtime=dt)
    q = round((free + down) / 2, -1)
    cases.append({"id": "persist-downtime-then-decision", "type": "persistence", "sessions": [
        ask("maintenance lead", f"Heads up: product group {grp} lines are fully down for maintenance on days 1 through 6 "
            "(capacity fraction 0). Please log it for planning.", {"kind": "recorded", "event": "downtime", "group": grp}),
        ask("sales lead", f"Can we take an extra {int(q)} units of {sku} due in 7 days without going short in the next two weeks?",
            {"kind": "yesno", "value": f.feasible(sku, q, 7, downtime=dt)}),
    ], "note": f"feasible without the downtime: {f.feasible(sku, q, 7)}"})

    sku, q1, q2 = "SOS005L04P", 4000, 2500
    cases.append({"id": "persist-two-users-backlog", "type": "persistence", "sessions": [
        ask("key account manager", f"Record that we accepted an extra {q1} units of {sku} for a distributor, due in 6 days.",
            {"kind": "recorded", "event": "accept_order", "sku": sku, "qty": q1}),
        ask("regional sales", f"Log that we've also accepted {q2} more units of {sku}, due in 9 days.",
            {"kind": "recorded", "event": "accept_order", "sku": sku, "qty": q2}),
        ask("customer service", f"What's the total open backlog for {sku} now, in units?",
            num(f.position(sku, accepted=q1 + q2)["backlog"])),
    ]})

    sku, due = "POV001L24P", 6
    alone = threshold(f, sku, due)
    q2 = round(alone * 0.8, -1)
    q1 = round(alone * 0.5, -1)
    cases.append({"id": "persist-accept-then-decision", "type": "persistence", "sessions": [
        ask("planning manager", f"We committed to an extra {int(q1)} units of {sku} due in 4 days. Please record it.",
            {"kind": "recorded", "event": "accept_order", "sku": sku, "qty": q1}),
        ask("sales lead", f"Another distributor wants {int(q2)} extra units of {sku} within {due} days. "
            "Can we take it without going short in the next two weeks?",
            {"kind": "yesno", "value": f.feasible(sku, q2, due, accepted=q1)}),
    ], "note": f"feasible if the first order were ignored: {f.feasible(sku, q2, due)}"})
    return cases


def main():
    cases = build(ROOT / "build" / "raw.db")
    out = ROOT / "eval" / "questions.json"
    out.write_text(json.dumps(cases, indent=1))
    by_type = {}
    for c in cases:
        by_type[c["type"]] = by_type.get(c["type"], 0) + 1
    print(f"wrote {out}: {len(cases)} cases, {sum(len(c['sessions']) for c in cases)} sessions", by_type)
    for c in cases:
        if c["type"] in ("decision", "persistence", "consistency"):
            last = c["sessions"][-1]["expect"]
            print(f"  {c['id']}: {last.get('value')}  {c.get('note', '')}")


if __name__ == "__main__":
    sys.exit(main())
