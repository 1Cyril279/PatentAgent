"""A failed performance gate must leave diagnostics without publishing a success."""
import json
from types import SimpleNamespace

import pytest

from scripts import benchmark_tool_runtime as benchmark


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["clustering", "trend_2"])
async def test_benchmark_records_failure_and_propagates(tmp_path, monkeypatch, failure):
    path = tmp_path / "events.jsonl"
    monkeypatch.setenv("PATENTAGENT_BENCHMARK_LOG", str(path))
    calls = iter(range(4))

    def get_tool(name):
        async def run(store, **params):
            if name == "analyze_clustering" and failure == "clustering":
                raise ValueError("sensitive detail")
            if name == "analyze_patent_trend" and next(calls) == 2:
                raise TimeoutError("sensitive detail")
            return object()
        return SimpleNamespace(run=run)

    monkeypatch.setattr(benchmark.tool_registry, "get_tool", get_tool)
    error = ValueError if failure == "clustering" else TimeoutError
    with pytest.raises(error, match="sensitive detail"):
        await benchmark._run(25)
    raw = path.read_text()
    assert "sensitive detail" not in raw
    events = [json.loads(line) for line in raw.splitlines()]
    assert events[1]["name"] == "lexical_search"
    assert events[1]["status"] == "success" and events[1]["seconds"] >= 0
    assert [e["status"] for e in events if e["name"] == failure] == ["start", error.__name__]
    if failure == "trend_2":
        assert events[-1]["name"] == "four_tool_concurrency"
        assert events[-1]["status"] == "TimeoutError"
        assert {e["name"] for e in events if e["name"].startswith("trend_")} == {
            f"trend_{i}" for i in range(4)
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("size,limited", [(1000, True), (1229, True), (1230, False), (1250, False)])
async def test_burst_gate_boundary(size, limited):
    from scripts.benchmark_capacity import _BURST_GATE, _run_burst

    async def reject(store):
        raise ValueError(_BURST_GATE)

    async def succeed(store):
        return "ok"

    tool = SimpleNamespace(run=reject, availability=lambda _: {
        "available": False, "missing_required_fields": [], "gate_failures": [_BURST_GATE],
        "reason": _BURST_GATE,
    })
    if limited:
        assert await _run_burst(tool, None, size) is None
        tool.run = succeed
        with pytest.raises(AssertionError, match="unexpectedly accepted"):
            await _run_burst(tool, None, size)
    else:
        with pytest.raises(ValueError, match=_BURST_GATE):
            await _run_burst(tool, None, size)
        tool.run = succeed
        assert await _run_burst(tool, None, size) == "ok"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["resource", "message", "available", "missing", "extra", "reason"])
async def test_burst_gate_cannot_mask_other_errors(fault):
    from scripts.benchmark_capacity import _BURST_GATE, _run_burst
    from tools.runtime import ResourceLimitError

    async def reject(store):
        if fault == "resource":
            raise ResourceLimitError(_BURST_GATE)
        raise ValueError("different" if fault == "message" else _BURST_GATE)

    tool = SimpleNamespace(run=reject, availability=lambda _: {
        "available": fault == "available",
        "missing_required_fields": ["year"] if fault == "missing" else [],
        "gate_failures": [_BURST_GATE, "extra"] if fault == "extra" else [_BURST_GATE],
        "reason": "other" if fault == "reason" else _BURST_GATE,
    })
    with pytest.raises(ValueError):
        await _run_burst(tool, None, 1000)
