"""Serve a twin to any MCP client (Claude Desktop, Claude Code, an agent framework) over stdio.

    python -m mm serve build/paint.db

The client sees the tools in `mm.tools.Workbench` and the definitions in `GUIDE`. Needs the
`mcp` package: pip install -e '.[serve]'.
"""

from pathlib import Path

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from mm.store import WINDOW_DAYS
from mm.tools import Workbench, run_tool

GUIDE = f"""A model of one manufacturer, kept up to date from its operational data. Call get_overview first:
it gives the current date, the product groups, known data issues and the most recent updates and decisions.

- "Day 1" is the day after the model's current date.
- available units = factory stock + storage stock - open backlog, per product.
- Demand and production rates are averages over the last {WINDOW_DAYS} recorded days.
- Opening balances and group capacity are inferred from the history, not given; get_overview says how.
- Material stock = opening stock + receipts - what production has used.
- The model keeps what used to be true. A supplier, cost, lead time or recipe that changed is still on
  record with the days it held (get_history, get_changes), and past months are summarised. When a question
  is about a past date, answer from that date's state, not today's.
- Projections assume recent rates continue. simulate says how often that goes wrong.
- Tools named record_* change the model for everyone who uses it. Use them only for decisions actually taken.
- If no tool answers a question, say so, or use run_sql and say that you did."""


def server(path: Path | str, actor: str = "mcp") -> Server:
    bench = Workbench(Path(path), actor)

    async def list_tools(_context, _params) -> types.ListToolsResult:
        tools = [
            types.Tool(name=t["name"], description=t["description"], input_schema=t["input_schema"])
            for t in bench.tools
        ]
        return types.ListToolsResult(tools=tools)

    async def call_tool(_context, params: types.CallToolRequestParams) -> types.CallToolResult:
        text, failed = run_tool(bench, params.name, params.arguments or {})
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=failed)

    return Server("manufacturer-model", instructions=GUIDE, on_list_tools=list_tools, on_call_tool=call_tool)


def main(path: Path | str) -> None:
    async def run() -> None:
        app = server(path)
        async with stdio_server() as (read, write):
            await app.run(read, write, app.create_initialization_options())

    anyio.run(run)
