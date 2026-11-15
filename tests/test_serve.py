import asyncio
import json

import pytest

from mm import paint, tables
from mm.__main__ import main
from mm.tools import SUPPLY_TOOLS, Workbench, run_tool


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A twin built by the command line from exported tables, then updated by it."""
    root = tmp_path_factory.mktemp("cli")
    tables.write(paint.generate(90), root / "exports")
    main(["build", str(root / "exports"), str(root / "twin.db")])
    tables.write(paint.generate(120), root / "exports")
    main(["update", str(root / "exports"), str(root / "twin.db")])
    return root


def test_command_line_builds_updates_and_shows(built, capsys):
    main(["show", str(built / "twin.db")])
    shown = json.loads(capsys.readouterr().out)
    assert (shown["products"], shown["days"], shown["materials"]) == (25, 120, 198)
    assert shown["source"] == paint.SOURCE
    assert len(shown["data_issues"]) == 2


def test_build_refuses_to_overwrite(built, capsys):
    with pytest.raises(SystemExit):
        main(["build", str(built / "exports"), str(built / "twin.db")])
    assert "exists" in capsys.readouterr().err


def test_workbench_offers_supply_tools_only_with_supply_data(built, real):
    supply = {t["name"] for t in SUPPLY_TOOLS}
    assert supply <= {t["name"] for t in Workbench(built / "twin.db", "tester").tools}
    assert not supply & {t["name"] for t in Workbench(real / "twin.db", "tester").tools}


def test_search_resolves_partial_names(built):
    bench = Workbench(built / "twin.db", "tester")
    found = json.loads(run_tool(bench, "search", {"text": "retail_0007"})[0])
    assert found == {"products": [{"sku": "Retail_0007", "group": "paint", "subgroup": "paint"}]}
    assert json.loads(run_tool(bench, "search", {"text": "no such thing"})[0]) == {}


def test_sql_fallback_cannot_write(built):
    bench = Workbench(built / "twin.db", "tester")
    assert json.loads(run_tool(bench, "run_sql", {"query": "SELECT COUNT(*) FROM sku"})[0])["rows"] == [[25]]
    assert run_tool(bench, "run_sql", {"query": "DELETE FROM sku"})[1]


def test_mcp_client_can_list_and_call_tools(built):
    pytest.importorskip("mcp")
    from mcp import Client

    from mm import serve

    async def session():
        async with Client(serve.server(built / "twin.db")) as client:
            names = [t.name for t in (await client.list_tools()).tools]
            capital = await client.call_tool("get_capital", {})
            missing = await client.call_tool("get_product", {"sku": "nope"})
            return client.instructions, names, capital, missing

    instructions, names, capital, missing = asyncio.run(session())
    assert instructions == serve.GUIDE
    assert {"get_overview", "search", "supplier_delay"} <= set(names)
    assert not capital.is_error and json.loads(capital.content[0].text)["materials_on_hand"] > 0
    assert missing.is_error and "unknown SKU" in missing.content[0].text


def test_a_runaway_query_is_stopped(built, monkeypatch):
    from mm import tools

    monkeypatch.setattr(tools, "QUERY_SECONDS", 0.2)
    bench = Workbench(built / "twin.db", "tester")
    endless = "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT COUNT(*) FROM n"
    text, failed = run_tool(bench, "run_sql", {"query": endless})
    assert failed and "stopped after" in text
    assert not run_tool(bench, "run_sql", {"query": "SELECT 1"})[1]
