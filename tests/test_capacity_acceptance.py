import asyncio
import threading

import pytest

from scripts.benchmark_tool_runtime import _dataset
from tools import tool_registry, runtime


@pytest.mark.asyncio
async def test_one_worker_and_one_audit_per_trend(monkeypatch):
    store = _dataset(250)
    calls = []
    original = runtime._pool.submit
    def submit(*args, **kwargs):
        calls.append("worker")
        return original(*args, **kwargs)
    monkeypatch.setattr(runtime._pool, "submit", submit)
    for name in ("audit", "dataset_fingerprint"):
        def measure(*args, method=getattr(store, name), key=name, **kw):
            calls.append(key)
            return method(*args, **kw)
        monkeypatch.setattr(store, name, measure)
    await tool_registry.get_tool("analyze_patent_trend").run(store, chart_type="yearly")
    assert calls.count("worker") == calls.count("audit") == calls.count("dataset_fingerprint") == 1


@pytest.mark.asyncio
async def test_memory_reservation_follows_cancelled_worker(monkeypatch):
    monkeypatch.setattr(runtime, "_workspace_limit", 100)
    ready, release, done = threading.Event(), threading.Event(), threading.Event()
    def work():
        with runtime.reserve_workspace(100):
            ready.set()
            release.wait(5)
        done.set()

    task = asyncio.create_task(runtime.run_cpu(work))
    try:
        assert await asyncio.to_thread(ready.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        with pytest.raises(runtime.ResourceLimitError), runtime.reserve_workspace(1):
            pass
    finally:
        release.set()
    assert await asyncio.to_thread(done.wait, 3)
    with runtime.reserve_workspace(100):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["analyze_lifecycle", "analyze_country_distribution", "analyze_entity_portfolio"])
async def test_split_statistics_match_global(name, monkeypatch):
    store = _dataset(350)
    tool = tool_registry.get_tool(name)
    original = store.iter_batches
    expected = await tool.execute(store)
    monkeypatch.setattr(store, "iter_batches", lambda columns: original(columns, batch_size=17))
    actual = await tool.execute(store)
    assert actual.model_dump() == expected.model_dump()


def test_whole_graph_budget_includes_input():
    from engine.citation import check_graph_budget
    store = _dataset(100)
    actual = check_graph_budget(store, 1024)
    assert check_graph_budget(store, actual) == actual
    with pytest.raises(runtime.ResourceLimitError):
        check_graph_budget(store, actual - 1 / 2**20)


@pytest.mark.asyncio
async def test_report_selects_one_of_hundred_turns(tmp_path, monkeypatch):
    from storage.conversation_store import ConversationStore
    repo = ConversationStore(tmp_path / "reports.sqlite")
    await repo.initialize()
    await repo.ensure_session("session", "fingerprint")
    for idx in range(100):
        turn = await repo.start_turn("session", f"prompt {idx}")
        await repo.record_execution("session", turn, f"execution{idx}", "analyze_lifecycle",
                                    {}, "completed", {"summary": str(idx)})
        if idx == 36:
            selected = turn
    decoded = []
    original = repo._decode_row
    def decode(row):
        if "turn_id" in row.keys():
            decoded.append(row["turn_id"])
        return original(row)
    monkeypatch.setattr(repo, "_decode_row", decode)
    detail = await repo.report_detail("session", selected)
    assert [item["id"] for item in detail["turns"]] == [selected]
    assert decoded == [selected]


def test_catalog_coverage_only_lives_for_one_request(monkeypatch):
    from patent_agent.api.routes.tools import tools_catalog
    store = _dataset(100)
    calls = []
    original = store.field_coverage
    def field(name):
        calls.append(name)
        return original(name)
    monkeypatch.setattr(store, "field_coverage", field)
    tools_catalog(store)
    first = calls.count("patent_number")
    tools_catalog(store)
    assert first == 1 and calls.count("patent_number") == 2


def test_hhi_preserves_legacy_rounding_order():
    from tools.advanced_tools import _bootstrap
    frame = _dataset(10000).get_columns(["year", "applicants"])
    assert _bootstrap(frame.loc[frame.year == 2004], "applicant", 200, 2046) == [0.125436, 0.129687]


@pytest.mark.parametrize("status,sha,valid", [
    ("passed", "candidate", True), ("passed", "old", False),
    ("skipped", "candidate", False), ("failed", "candidate", False),
])
def test_macos_candidate_gate(status, sha, valid):
    from macos.smoke import accepted
    report = {"status": status, "sha256": sha,
              "runtime": {"record_count": 100000, "benchmarks": [
                  {"name": name, "elapsed_seconds": .01} for name in (
                      "lexical_search", "clustering", "technology_effect_matrix", "four_tool_concurrency")
              ]}, "retrieval": {"records": 100000, "first_query_seconds": .01}}
    assert accepted(report, "candidate") is valid
    report["runtime"]["benchmarks"].pop()
    assert not accepted(report, "candidate")


@pytest.mark.asyncio
async def test_over_maximum_stops_before_any_read():
    from types import SimpleNamespace
    too_large = SimpleNamespace(record_count=1_000_001)
    with pytest.raises(runtime.ResourceLimitError, match="1,000,001"):
        await tool_registry.get_tool("analyze_patent_trend").run(too_large, chart_type="yearly")


def split_store(tmp_path, frame, width):
    from storage.columnar import ParquetStore
    return ParquetStore.build(tmp_path, (
        frame.iloc[i:i + width] for i in range(0, len(frame), width)
    ), "synthetic_benchmark", {})


@pytest.mark.parametrize("coverage", [79, 80])
def test_family_gate_uses_global_population(tmp_path, coverage):
    frame = _dataset(100)._df.copy()
    frame["family_id"] = [f"family-{i % 40}" if i < coverage else "" for i in range(100)]
    store = split_store(tmp_path, frame, 20)
    scope = {"family_deduplication": "inpadoc"}
    if coverage == 79:
        with pytest.raises(ValueError, match="80%"):
            store.filtered_by_scope(scope)
    else:
        view = store.filtered_by_scope(scope)
        assert view.record_count == 60
        assert view._scope_record_count_before_family_dedup == 100
        assert sum(view.get_columns(["family_id"]).family_id == "family-1") == 1


def test_application_earliest_date_and_complete_digest_across_partitions(tmp_path):
    import hashlib
    import json
    from engine.trend import select_trend_population
    frame = _dataset(3)._df.copy()
    frame["application_number"] = "US1234567"
    frame["publication_date"] = ["2022-01-02", "2019-03-10", ""]
    store = split_store(tmp_path, frame, 1)
    options = dict(count_unit="applications", chart_type="yearly")
    selected, members, metadata = select_trend_population(store, **options)
    assert len(selected) == 1 and list(members) == ["2019"]
    assert members["2019"][0]["publication_numbers"] == frame.patent_number.tolist()
    assert members["2019"][0]["date"] == "2019-03-10"
    raw = json.dumps(members["2019"], sort_keys=True, separators=(",", ":")).encode()
    assert metadata["evidence_bins"]["2019"]["membership_sha256"] == hashlib.sha256(raw).hexdigest()
    assert select_trend_population(store, year_start=2020, **options)[0].empty


@pytest.mark.parametrize("mode,total", [
    ("assignment_count", 6), ("unique_patents", 3), ("family_normalized", 2),
])
def test_ipc_uses_global_keys_and_preserves_year(mode, total):
    from engine.ipc_analysis import compute_ipc_year_matrix
    frame = _dataset(3)._df.copy()
    frame["year"] = [2020, 2020, 2021]
    frame["family_id"] = "family"
    frame["ipc"] = "H01M;H02J;Z99X"
    batches = (frame.iloc[i:i+1] for i in range(3))
    result = compute_ipc_year_matrix(batches, mode)
    assert sum(map(sum, result.matrix)) == total
    assert result.matrix == compute_ipc_year_matrix(frame, mode).matrix


@pytest.mark.asyncio
async def test_global_leader_not_first_in_any_partition(tmp_path, monkeypatch):
    frame = _dataset(15)._df.copy()
    frame["applicants"] = [name for team in ("Alpha", "Beta", "Gamma")
                           for name in [team] * 3 + ["Global"] * 2]
    store = split_store(tmp_path, frame, 5)
    batches = store.iter_batches
    monkeypatch.setattr(store, "iter_batches", lambda cols: batches(cols, batch_size=5))
    result = await tool_registry.get_tool("analyze_entity_portfolio").execute(store, top_n=1)
    assert len(result.data) == 1
    assert result.data[0]["aliases"] == ["Global"]
    assert result.data[0]["record_count"] == 6


@pytest.mark.asyncio
async def test_citation_star_rejected_before_ranking(monkeypatch):
    from engine import citation
    store = _dataset(2002)
    store._df["backward_citations"] = store._df.patent_number.iloc[0]
    monkeypatch.setattr(citation, "find_key_patents", lambda *a, **kw: pytest.fail("ranked early"))
    with pytest.raises(runtime.ResourceLimitError, match="共引和耦合"):
        await tool_registry.get_tool("analyze_citation_network").execute(store)


@pytest.mark.asyncio
@pytest.mark.parametrize("repetitions", [0, 200, 1000])
async def test_exact_resampling_count(repetitions):
    import numpy as np
    store = _dataset(4)
    store._df["year"] = 2000
    store._df["applicants"] = ["Alpha", "Alpha", "Beta", "Beta"]
    result = await tool_registry.get_tool("analyze_concentration").execute(
        store, bootstrap_samples=repetitions,
    )
    assert result.result_metadata["bootstrap_samples"] == repetitions
    actual = result.data[0]["hhi_bootstrap_95pct"]
    if repetitions:
        draws = np.random.default_rng(42).integers(0, 4, (repetitions, 4))
        shares = (draws < 2).mean(axis=1)
        values = shares ** 2 + (1 - shares) ** 2
        assert actual == [round(float(np.quantile(values, q)), 6) for q in (.025, .975)]
    else:
        assert actual is None


def test_term_reader_preserves_whole_sequence_and_per_call_scope(monkeypatch):
    from engine import preprocessing as prep
    calls = []

    def tag(words):
        calls.append(tuple(words))
        return [(word, "NN" if i % 2 == 0 else "VB") for i, word in enumerate(words)]

    monkeypatch.setattr(prep, "_local_tagger", lambda: tag)
    read = prep.term_reader()
    first = read("battery 42 sensor")
    assert first == ("battery",)
    assert read("battery 51 sensor") == first
    assert read("sensor 51 battery") == ("sensor",)
    assert calls == [("battery", "sensor"), ("sensor", "battery")]
    assert prep.term_reader()("battery 42 sensor") == first
    assert len(calls) == 3
    for text in ("电池 材料 battery 13 sensor", "传感器 文本", "battery 23 degreesC sensor",
                 "sensor battery " * 200, "battery " * 130, "battery " * 400):
        assert read(text) == tuple(prep.document_terms(text, tagger=tag))


def test_term_reader_limits_cache_for_long_text_and_long_sequences(monkeypatch):
    from engine import preprocessing as prep
    calls, analyses = [], []
    original = prep.document_terms

    def tag(words):
        calls.append(len(words))
        return [(word, "NN") for word in words]

    def parse(text, *args, **kw):
        analyses.append(len(text))
        return original(text, *args, **kw)

    monkeypatch.setattr(prep, "_local_tagger", lambda: tag)
    monkeypatch.setattr(prep, "document_terms", parse)
    read = prep.term_reader()
    for size in (256, 257, 2048, 2049):
        text = "battery".ljust(size)
        assert read(text) == read(text) == ("battery",)
    assert analyses == [256, 257, 2048, 2049, 2049]
    assert calls == [1]
    for suffix in (" 11", " 22"):
        read("battery " * 129 + suffix)
        read("battery" * 300 + suffix)
    assert calls == [1, 129, 1, 129, 1]


@pytest.mark.parametrize("source_format", ["auto", "google_patents_jsonl"])
@pytest.mark.parametrize("position", [0, 1])
def test_managed_google_line_limit_rejects_partial_file(tmp_path, monkeypatch, source_format, position):
    from engine.adapters import base
    from engine.adapters.google_patents import GooglePatentsExportAdapter
    from patent_agent.application.services import DatasetImportService

    monkeypatch.setattr(base, "MAX_MANAGED_JSONL_BYTES", 256)
    first = b'{"publication_number":"US-123-A1","family_id":"F"}'
    second = b'{"publication_number":"US-456-B2","family_id":"F"}'
    lines = [first.ljust(255) + b"\n", second.ljust(255) + b"\n"]
    lines[position] = b" " + lines[position]
    path = tmp_path / "records.jsonl"
    path.write_bytes(b"".join(lines))
    with pytest.raises(base.OversizedJsonLine, match=f"第 {position+1} 行"):
        DatasetImportService().load_columnar(str(tmp_path), source_format)
    assert not list(tmp_path.glob(".pa-*"))
    assert len(GooglePatentsExportAdapter().parse_file(str(path))) == 2
    lines[position] = lines[position][1:]
    path.write_bytes(b"".join(lines))
    assert DatasetImportService().load_columnar(str(tmp_path), source_format).record_count == 2


def test_explicit_manifest_rejects_whole_oversized_line_import(tmp_path, monkeypatch):
    import hashlib
    import json
    import shutil
    from engine.adapters import base
    from patent_agent.application.services import DatasetImportService

    root = tmp_path / "sample"
    from pathlib import Path
    shutil.copytree(Path(__file__).parent / "fixtures/official_formats", root)
    manifest = root / "patentagent-import.json"
    payload = json.loads(manifest.read_text())
    target = payload["files"].pop(0)
    payload["files"].append(target)
    path = root / target["path"]
    limit = max(map(len, path.read_bytes().splitlines(keepends=True)))
    monkeypatch.setattr(base, "MAX_MANAGED_JSONL_BYTES", limit)
    path.write_bytes(path.read_bytes() + b"\n" + b" " * (limit + 1))
    target["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(payload))
    with pytest.raises(base.OversizedJsonLine):
        DatasetImportService().load_columnar(str(root))
    assert not list(root.glob(".pa-*"))


def test_managed_json_budget_checked_before_detection(tmp_path, monkeypatch):
    from engine.adapters.uspto import USPTOFileWrapperJsonAdapter
    from patent_agent.application.services import DatasetImportService
    with (tmp_path / "too_big.json").open("wb") as output:
        output.truncate(32 * 2**20 + 1)
    monkeypatch.setattr(USPTOFileWrapperJsonAdapter, "detect",
                        lambda *a: pytest.fail("read before size check"))
    with pytest.raises(ValueError, match="32 MiB"):
        DatasetImportService().load_columnar(str(tmp_path))
    assert not list(tmp_path.glob(".pa-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("metric", ["publications", "families", "grants", "citations"])
@pytest.mark.parametrize("parent", [False, True])
async def test_entity_disk_ranking_matches_memory(monkeypatch, tmp_path, metric, parent):
    from tools import advanced_tools as advanced
    store = _dataset(9)
    store._df["applicants"] = ["a;b", "b", "a", "c", "d", "d", "c", "", "a;b"]
    store._df["family_members"] = "US1A1"
    store._df["grant_date"] = ["2020-01-01", "", "2020-01-01"] * 3
    store._df["forward_citations"] = ["v;w", "a", ""] * 3
    store._df["family_id"] = ["F", "F", "G", "H", "I", "I", "H", "", "J"]
    store._df.loc[8, "patent_number"] = store._df.patent_number.iloc[0]
    # Separate ids, including two with the same canonical label, and a repeated parent.
    def names(row, role):
        return [(key, "Same" if key in ("c", "d") else key, "alias-" + key)
                for key in row["applicants"].split(";") if key]
    monkeypatch.setattr(advanced, "_party_names", names)
    monkeypatch.setattr(advanced.tempfile, "tempdir", str(tmp_path))
    options = dict(metric=metric, top_n=2, group_by_parent=parent, reviewed_parent_map=[
        {"entity_id": key, "reviewed": True, "parent_name": "Company"} for key in ("a", "b")
    ])
    tool = advanced.EntityPortfolioTool()
    expected = await tool.execute(store, **options)
    monkeypatch.setattr(advanced, "_ENTITY_MEMORY_LIMIT", 1)
    result = await tool.execute(store, **options)
    assert result.model_dump() == expected.model_dump()
    assert result.result_metadata["unresolved_record_count"] == 1
    assert not list(tmp_path.glob("pa-entities-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_disk_ranking_cleanup_on_failure(monkeypatch, tmp_path, cancel):
    from types import SimpleNamespace
    from tools import advanced_tools as advanced
    store = _dataset(50)
    monkeypatch.setattr(advanced, "_ENTITY_MEMORY_LIMIT", 1)
    monkeypatch.setattr(advanced.tempfile, "tempdir", str(tmp_path))
    if cancel:
        original = advanced.checkpoint
        def check():
            if list(tmp_path.glob("pa-entities-*/rank.sqlite")):
                raise asyncio.CancelledError()
            original()
        monkeypatch.setattr(advanced, "checkpoint", check)
    else:
        monkeypatch.setattr(advanced.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(asyncio.CancelledError if cancel else runtime.ResourceLimitError):
        await advanced.EntityPortfolioTool().execute(store)
    assert not list(tmp_path.glob("pa-entities-*"))


@pytest.mark.asyncio
async def test_zero_random_audit_avoids_full_number_read(monkeypatch):
    from tools import advanced_tools, search_tool
    from types import SimpleNamespace
    store = _dataset(25)
    original = store.get_columns
    def guarded(columns):
        assert columns != ["patent_number"]
        return original(columns)
    monkeypatch.setattr(store, "get_columns", guarded)
    hits = [SimpleNamespace(patent_number=store._df.patent_number.iloc[1])]
    monkeypatch.setattr(search_tool, "_get_searcher",
                        lambda *args: SimpleNamespace(hybrid_search=lambda **kw: hits))
    result = await advanced_tools.SearchStrategyAuditTool().execute(
        store, [{"query": "battery"}], random_audit_sample_size=0,
    )
    assert result.result_metadata["random_nonreturned_audit_candidates"] == []
    assert result.data[0]["returned_count"] == 1


@pytest.mark.asyncio
async def test_cold_versions_serialize_and_waiter_cancellation_is_isolated(monkeypatch):
    from patent_agent.application.dataset_runtime import DatasetRuntimeManager
    manager = DatasetRuntimeManager(None, None)
    started, release = asyncio.Event(), asyncio.Event()
    order = []
    async def load(key):
        order.append(key)
        if key == "a":
            started.set()
            await release.wait()
        return key
    monkeypatch.setattr(manager, "_load", load)
    owner = asyncio.create_task(manager.get("a"))
    await asyncio.wait_for(started.wait(), 2)
    shared = asyncio.create_task(manager.get("a"))
    other = asyncio.create_task(manager.get("b"))
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    await asyncio.sleep(0)
    assert order == ["a"]
    release.set()
    assert await asyncio.wait_for(asyncio.gather(shared, other), 2) == ["a", "b"]
    assert order == ["a", "b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("cycle", [False, True])
async def test_sparse_graph_matches_complete_graph(tmp_path, monkeypatch, cycle):
    from engine import citation

    frame = _dataset(300)._df.copy()
    numbers = frame.patent_number.tolist()
    refs = [numbers[(i+151) % 300] if not i % 4 else "" for i in range(300)]
    refs[0] = numbers[1]
    refs[1] = numbers[0] if cycle else numbers[2]
    refs[2] = numbers[3]
    refs[3] = numbers[4]
    refs[4] = "EXT123"
    frame["backward_citations"] = refs
    store = split_store(tmp_path, frame, 41)
    for tool_name in ("analyze_citation_network", "analyze_patent_valuation"):
        tool = tool_registry.get_tool(tool_name)
        expected = await tool.execute(store, top_n=3)
        with monkeypatch.context() as patch:
            patch.setattr(citation, "COMPACT_GRAPH_MIN", 1)
            result = await tool.execute(store, top_n=3)
        assert result.data == expected.data
        assert result.warnings == expected.warnings
        assert result.result_metadata == expected.result_metadata
        if tool_name == "analyze_patent_valuation":
            assert result.coverage == expected.coverage


def test_sparse_index_rejects_unrepresentable_edges(tmp_path):
    from engine.sparse_citation import sparse_index

    frame = _dataset(20)._df.copy()
    frame["backward_citations"] = "US111;US222"
    store = split_store(tmp_path, frame, 5)
    with pytest.raises(runtime.ResourceLimitError, match="目标"):
        sparse_index(store)


@pytest.mark.asyncio
async def test_batched_annual_and_cooperation_match_dataframe(tmp_path, monkeypatch):
    from engine import network_analysis, roadmap

    frame = _dataset(123)._df.copy()
    frame["applicant_canonical_names"] = ["A;B" if i % 2 else "A;C" for i in range(123)]
    store = split_store(tmp_path, frame, 15)
    batches = store.iter_batches
    monkeypatch.setattr(store, "iter_batches", lambda cols: batches(cols, batch_size=10))
    expected = roadmap.compute_roadmap_data(frame)
    assert roadmap.annual_batches(store, 3).data == expected.data
    result = await tool_registry.get_tool("analyze_co_network").execute(store)
    expected = network_analysis.compute_co_occurrence(
        frame.assign(applicants=frame.applicant_canonical_names)
    )
    assert result.edges == expected.edges
    assert sum(e["weight"] for e in result.edges) == 123


@pytest.mark.asyncio
async def test_compact_screening_without_reference_columns_counts_isolates(tmp_path, monkeypatch):
    from engine import citation
    store = split_store(tmp_path, _dataset(101)._df, 25)
    monkeypatch.setattr(citation, "COMPACT_GRAPH_MIN", 1)
    result = await tool_registry.get_tool("analyze_patent_valuation").execute(store, top_n=3)
    assert result.coverage["network_nodes"] == 101
    assert result.coverage["network_edges"] == 0
