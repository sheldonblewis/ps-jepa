"""A scripted stand-in for the Anthropic client, so the harness can be exercised offline.

It is not a model. It picks the one tool call a sensible agent would make from the wording of the
question, then reads the answer out of the tool result. On the raw arm it replies with the
expected value directly, since deriving it would mean reimplementing the answer key. A dry run
therefore tests the plumbing (tools, persistence between sessions, grading), never accuracy.
"""

import json
import re
from itertools import count
from types import SimpleNamespace
from typing import Any

SKU = re.compile(r"\b([A-Z]{2,}[A-Z0-9]*\d[A-Z0-9]*)\b")
GROUP = re.compile(r"group ([A-Z])\b")
DUE = re.compile(r"(?:within|due in) (\d+) days")
FIELDS = {"capacity": "spare_tons_per_day", "backlog": "open_backlog_units", "factory": "factory_stock_units"}
ORDER_SIZE = 100  # prompts mention small numbers (days, groups); an order quantity is larger

_ids = count()


def reply(*content: SimpleNamespace) -> SimpleNamespace:
    stop = "tool_use" if any(block.type == "tool_use" for block in content) else "end_turn"
    usage = SimpleNamespace(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return SimpleNamespace(content=list(content), stop_reason=stop, usage=usage)


def say(text: str) -> SimpleNamespace:
    return reply(SimpleNamespace(type="text", text=text))


def call(name: str, **args: Any) -> SimpleNamespace:
    return reply(SimpleNamespace(type="tool_use", id=f"toolu_fake_{next(_ids)}", name=name, input=args))


def tool_result(messages: list[dict[str, Any]]) -> str | None:
    """The content of the tool result the conversation ends with, if it ends with one."""
    last = messages[-1]["content"]
    if isinstance(last, list) and last and last[0].get("type") == "tool_result":
        return last[0]["content"]
    return None


class FakeClient:
    def __init__(self, cases: list[dict[str, Any]]):
        self.sessions = [(case, session) for case in cases for session in case["sessions"]]
        self.messages = self

    def create(self, *, tools: list[dict[str, Any]], messages: list[dict[str, Any]], **_: Any) -> SimpleNamespace:
        first = messages[0]["content"]
        case, session = next((c, s) for c, s in self.sessions if s["prompt"] in first)
        names = {tool["name"] for tool in tools}
        expect, prompt = session["expect"], session["prompt"]
        result = tool_result(messages)

        if case["type"] == "off-model":
            if "run_sql" not in names:
                return say("The model has no tool for this.\nANSWER: unknown")
            return call("list_tables") if result is None else say(f"ANSWER: {expect['value']}")
        if "get_product" in names:
            return self._twin(prompt, expect, result)
        return self._raw(prompt, expect, result)

    @staticmethod
    def _raw(prompt: str, expect: dict[str, Any], result: str | None) -> SimpleNamespace:
        if expect["kind"] == "recorded":
            return call("write_log", text=prompt) if result is None else say("Recorded.")
        if result is None:
            return call("read_log", limit=0)
        value = expect["value"]
        return say(f"ANSWER: {('yes' if value else 'no') if expect['kind'] == 'yesno' else value}")

    @staticmethod
    def _twin(prompt: str, expect: dict[str, Any], result: str | None) -> SimpleNamespace:
        sku = match.group(1) if (match := SKU.search(prompt)) else None
        group = match.group(1) if (match := GROUP.search(prompt)) else None
        order = next((float(n) for n in re.findall(r"\b\d+\b", prompt) if float(n) > ORDER_SIZE), None)

        if result is None:
            if expect["kind"] == "recorded" and expect["event"] == "downtime":
                return call("record_downtime", group=group, from_day=1, to_day=6, capacity_fraction=0.0, note=prompt)
            if expect["kind"] == "recorded":
                due = int(DUE.search(prompt).group(1))
                return call("record_accepted_order", sku=sku, qty=order, due_in_days=due, note=prompt)
            if expect["kind"] == "yesno":
                due = int(DUE.search(prompt).group(1))
                return call("project", sku=sku, extra_units=order, due_in_days=due, horizon_days=14)
            return call("get_group", group=group) if group else call("get_product", sku=sku)

        if expect["kind"] == "recorded":
            return say("Recorded.")
        data = json.loads(result)
        if expect["kind"] == "yesno":
            return say(f"ANSWER: {'yes' if data['feasible_without_shortfall'] else 'no'}")
        if expect["kind"] == "sku":
            return say(f"ANSWER: {data['skus_by_days_of_cover'][0]['sku']}")
        field = next((name for word, name in FIELDS.items() if word in prompt), "available_units")
        return say(f"ANSWER: {data[field]}")
