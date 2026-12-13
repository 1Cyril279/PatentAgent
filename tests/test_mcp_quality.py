"""MCP contracts exercised with isolated synthetic data and SDK sessions."""

from copy import deepcopy
import json

import httpx
from jsonschema import Draft202012Validator
from mcp.shared.memory import create_connected_server_and_client_session as connect
import pandas as pd
import pytest
import uvicorn

from patent_mcp import MCPServerConfig, create_server, run_http
from patent_mcp.adapters import coerce_args, tool_to_mcp_tool
from patent_mcp.comparison import compare_patents
from patent_mcp.history import main as manage_history
from storage.datastore import PatentDataStore
from tools import tool_registry


def synthetic_store():
    rows = []
    for index in range(5):
        claim = {
            "number": 1, "text": f"cell; layer {index}", "is_independent": True, "depends_on": [],
            "language": "en", "structure_source": "synthetic", "structure_status": "source_structured",
        }
        rows.append({
            "patent_number": f"US{index}A1", "title": "<script>test</script>",
            "applicants": "Synthetic", "inventors": "Test", "ipc": f"H01M;G0{index}",
            "date": "2020-01-01", "publication_date": "2020-01-01",
            "kind_code": "A1", "abstract": f"battery layer {index}",
            "claims_json": json.dumps([claim]) if index < 4 else "[]",
        })
    return PatentDataStore(pd.DataFrame(rows))


@pytest.mark.parametrize("tool", tool_registry.list_tools(), ids=lambda t: t.name)
def test_registry_contract(tool):
    original = deepcopy(tool.effective_parameters)
    schema = tool_to_mcp_tool(tool).inputSchema
    assert schema["properties"].keys() == original.keys()
    assert tool.effective_parameters == original
    assert all(p["description"] and "required" not in p for p in schema["properties"].values())
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    validator.validate(schema["examples"][0])
    assert not validator.is_valid({"unknown_parameter": True})


def test_conversion_preserves_scope_and_rejects_lossy_values():
    tool = tool_registry.get_tool("audit_trend_robustness")
    params = coerce_args(tool, {"scope": {"ipc_prefixes": ["G"]}, "year_start": "2020", "ipc_filter": "A;B"})
    assert params == {"scope": {"ipc_prefixes": ["G"]}, "year_start": 2020, "ipc_filter": ["A", "B"]}
    for value in (True, 3.5):
        with pytest.raises(ValueError):
            tool.validate_params(coerce_args(tool, {"year_start": value}))


@pytest.mark.asyncio
async def test_layered_comparison():
    store = synthetic_store()
    numbers = ["US1A1", "US0A1", "US4A1", "MISSING"]
    result = await compare_patents(store, numbers, ["cell"])
    assert [row["patent_number"] for row in result.data] == numbers
    assert result.data[-1]["status"] == "not_found"
    assert result.data[2]["claims_status"] == "insufficient_evidence"
    assert result.pairs[0]["claim_elements"]["common"] == ["cell"]
    assert result.pairs[0]["ipc"]["left_only"] == ["G01"]
    assert result.pairs[1]["claim_elements"] == {"status": "insufficient_evidence"}
    assert result.data[0]["claims"][0]["source_evidence_path"].startswith("record://US1A1")
    store.get_all().loc[:, "claims_json"] = "[]"
    result = await compare_patents(store, numbers)
    assert result.result_metadata["claim_gate"]
    assert result.pairs[0]["ipc"]["common"] == ["H01M"]
    assert "claims" not in result.data[0]
    store.get_all().loc[2, "patent_number"] = "US1A1"
    assert (await compare_patents(store, numbers)).data[0]["status"] == "ambiguous"


def session_server(config, local_stdio=False):
    server, manager = create_server(config, local_stdio=local_stdio)
    store = synthetic_store()

    async def get_store():
        return store

    manager.get_store = get_store
    return server


async def record(client, name="get_dataset_summary", params=None):
    reply = await client.call_tool(name, params or {})
    assert not reply.isError, reply.content
    return json.loads(reply.content[-1].text)["record_id"]


@pytest.mark.asyncio
async def test_two_clients_reports_and_error_recovery(tmp_path):
    server = session_server(MCPServerConfig(history_dir=str(tmp_path / "ignored")))
    async with connect(server) as first, connect(server) as second:
        assert len((await first.list_tools()).tools) == 28
        for name, params in [
            ("compare_patents", {"patent_numbers": ["US1A1", "US1A1"]}),
            ("audit_trend_robustness", {"year_start": 3.5}),
            ("monitor_patent_changes", {"strategy_id": "demo", "strategy_version": 1, "query": "x", "update_baseline": True}),
            ("search_patents", {"query": "x" * 33000}),
        ]:
            assert (await first.call_tool(name, params)).isError
        a = await record(first)
        b = await record(first, "compare_patents", {"patent_numbers": ["US0A1", "US4A1"]})
        params = {"record_ids": [a, b], "title": "<script>title</script>"}
        assert (await second.call_tool("export_analysis_report", params)).isError
        report = await first.call_tool("export_analysis_report", params)
        assert not report.isError
        html = report.content[1].resource.text
        assert "<script>" not in html and "&lt;script&gt;" in html
        assert "insufficient_evidence" in html and "content_hash" in html
        assert html.index(a) < html.index(b)
    assert not (tmp_path / "ignored").exists()


@pytest.mark.asyncio
async def test_local_opt_in_restart_source_and_clear(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_INPUT_DIR", str(tmp_path / "source"))
    monkeypatch.setenv("MCP_HISTORY_DIR", str(tmp_path / "private"))
    config = MCPServerConfig.from_env()
    config.max_items_in_result = 2
    async with connect(session_server(config, True)) as client:
        params = {"record_ids": [await record(client)]}
    async with connect(session_server(config, True)) as client:
        report = await client.call_tool("export_analysis_report", params)
        assert "证据已截断" in report.content[1].resource.text
    other = deepcopy(config)
    other.input_dir += "-different"
    async with connect(session_server(other, True)) as client:
        assert (await client.call_tool("export_analysis_report", params)).isError
    monkeypatch.setattr("sys.argv", ["history", "clear"])
    manage_history()
    async with connect(session_server(config, True)) as client:
        assert (await client.call_tool("export_analysis_report", params)).isError


@pytest.mark.asyncio
async def test_http_authenticated_initialize(monkeypatch, tmp_path):
    async def serve(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.config.app), base_url="http://localhost") as client:
            assert (await client.post("/mcp")).status_code == 401
            response = await client.post("/mcp", headers={
                "Authorization": "Bearer test", "Accept": "application/json, text/event-stream",
            }, json={
                "jsonrpc": "2.0", "id": 1, "method": "initialize",
                "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "test", "version": "1"}},
            })
            assert response.status_code == 200
            assert response.headers["mcp-session-id"]
            assert response.json()["result"]["serverInfo"]["name"] == "patent-agent"

    monkeypatch.setattr(uvicorn.Server, "serve", serve)
    await run_http(MCPServerConfig(auth_token="test", input_dir=str(tmp_path)))
