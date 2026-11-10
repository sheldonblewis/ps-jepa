import json
import re
from itertools import count
from types import SimpleNamespace as NS

_ids = count()


def _text(t):
    return NS(type="text", text=t)


def _call(name, **args):
    return NS(type="tool_use", id=f"toolu_fake_{next(_ids)}", name=name, input=args)


def _resp(content, stop):
    return NS(
        content=content,
        stop_reason=stop,
        usage=NS(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0),
    )


class FakeClient:
    def __init__(self, cases):
        self.sessions = [(c, s) for c in cases for s in c["sessions"]]
        self.messages = self

    def _find(self, prompt):
        for case, session in self.sessions:
            if session["prompt"] in prompt:
                return case, session
        raise LookupError(prompt)

    def create(self, *, tools, messages, **_):
        case, session = self._find(messages[0]["content"])
        arm = "twin" if any(t["name"] == "get_product" for t in tools) else "raw"
        expect, prompt = session["expect"], session["prompt"]
        sku = (re.findall(r"\b([A-Z]{2,}[A-Z0-9]*\d[A-Z0-9]*)\b", prompt) or [None])[0]
        grp = (re.findall(r"group ([A-Z])\b", prompt) or [None])[0]
        nums = [float(n) for n in re.findall(r"\b(\d+)\b", prompt)]

        if case["type"] == "off-model":
            return self._off_model(tools, messages, expect)

        last = messages[-1]["content"]
        if isinstance(last, list) and last and isinstance(last[0], dict) and last[0].get("type") == "tool_result":
            out = last[0]["content"]
            if expect["kind"] == "recorded":
                return _resp([_text("Recorded.")], "end_turn")
            if arm == "raw":
                value = expect["value"]
                value = ("yes" if value else "no") if expect["kind"] == "yesno" else value
                return _resp([_text(f"ANSWER: {value}")], "end_turn")
            data = json.loads(out)
            if expect["kind"] == "yesno":
                value = "yes" if data["feasible_without_shortfall"] else "no"
            elif expect["kind"] == "sku":
                value = data["skus_by_days_of_cover"][0]["sku"]
            elif "capacity" in prompt:
                value = data["spare_tons_per_day"]
            elif "backlog" in prompt:
                value = data["open_backlog_units"]
            elif "factory" in prompt:
                value = data["factory_stock_units"]
            else:
                value = data["available_units"]
            return _resp([_text(f"ANSWER: {value}")], "end_turn")

        if expect["kind"] == "recorded":
            if arm == "raw":
                return _resp([_call("write_log", text=prompt)], "tool_use")
            if expect["event"] == "downtime":
                return _resp(
                    [_call("record_downtime", group=grp, from_day=1, to_day=6, capacity_fraction=0.0, note=prompt)],
                    "tool_use",
                )
            due = int(re.search(r"due in (\d+) days", prompt).group(1))
            qty = next(n for n in nums if n > 100)
            return _resp([_call("record_accepted_order", sku=sku, qty=qty, due_in_days=due, note=prompt)], "tool_use")
        if arm == "raw":
            return _resp([_call("read_log", limit=0)], "tool_use")
        if expect["kind"] == "yesno":
            qty = next(n for n in nums if n > 100)
            due = int(re.search(r"(?:within|due in) (\d+) days", prompt).group(1))
            return _resp([_call("project", sku=sku, extra_units=qty, due_in_days=due, horizon_days=14)], "tool_use")
        if grp:
            return _resp([_call("get_group", group=grp)], "tool_use")
        return _resp([_call("get_product", sku=sku)], "tool_use")

    @staticmethod
    def _off_model(tools, messages, expect):
        if not any(t["name"] == "run_sql" for t in tools):
            return _resp([_text("The model has no tool for this.\nANSWER: unknown")], "end_turn")
        if len(messages) == 1:
            return _resp([_call("list_tables")], "tool_use")
        return _resp([_text(f"ANSWER: {expect['value']}")], "end_turn")
