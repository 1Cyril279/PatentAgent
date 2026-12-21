"""Cold-build and reopen the managed store. Print every completed phase even on failure."""
import argparse
import asyncio
import json
import platform
from pathlib import Path
import tempfile
from time import perf_counter

from scripts.benchmark_tool_runtime import _dataset, _peak_rss_mb
from storage.columnar import ParquetStore
from tools import tool_registry


_BURST_GATE = "近期增长词至少需要 5 个各含 50 件记录的完整年度"


async def _run_burst(tool, store, size):
    # Synthetic fixture cycles over 25 years. Derive the expected gate independently.
    limited = sum(len(range(i, size, 25)) >= 50 for i in range(25)) < 5
    try:
        result = await tool.run(store)
    except ValueError as exc:
        if not limited or type(exc) is not ValueError or str(exc) != _BURST_GATE:
            raise
        availability = tool.availability(store)
        if (availability["available"] is not False or availability["missing_required_fields"] != []
                or availability["gate_failures"] != [_BURST_GATE] or availability["reason"] != _BURST_GATE):
            raise
        return None
    if limited:
        raise AssertionError("growth-term gate unexpectedly accepted an undersized fixture")
    if result is None:
        raise AssertionError("growth-term tool returned no result")
    return result


async def run(size, root, output, extended=False, relations=False):
    if relations and (size != 1_000_000 or extended):
        raise ValueError("--relations requires --records 1000000 and runs separately from --extended")
    def emit(step, **values):
        row = dict(step=step, records=size, seconds=round(perf_counter()-start, 4),
                   peak_rss_mb=_peak_rss_mb(), **values)
        print(json.dumps(row), flush=True)
        with output.open("a", encoding="utf8") as f:
            print(json.dumps(row), file=f)
    def batches():
        for offset in range(0, size, 8192):
            frame = _dataset(min(8192, size-offset), offset)._df
            if relations:
                ids = range(offset, offset + len(frame))
                frame = frame.drop(columns=["applicant_entity_ids", "applicant_canonical_names"], errors="ignore")
                frame["country"] = "CN"
                frame["patent_number"] = [f"CN{i:09d}A1" for i in ids]
                frame["backward_citations"] = [
                    f"CN{(i + 500001) % size:09d}A1" if i % 5 == 0 else "" for i in ids
                ]
                frame["applicants"] = [
                    f"Entity {i % 200}" + (";Research Center" if i % 10 == 0 else "") for i in ids
                ]
            yield frame
    start = perf_counter()
    emit("start", platform=platform.platform(), python=platform.python_version(),
         fixture="relations_v1" if relations else "synthetic_benchmark_v1", batch_size=8192)
    name = "build"
    try:
        store = ParquetStore.build(root, batches(), "synthetic_benchmark", {})
        assert store.record_count == size
        receipt = store._import_report
        identity = store.dataset_fingerprint()
        emit(name, content_hash=identity,
             disk_bytes=sum(f.stat().st_size for f in root.rglob("*") if f.is_file()))
        del store
        name = "reopen"
        start = perf_counter()
        store = ParquetStore.open(root, receipt)
        assert store.snapshot().content_hash == identity
        assert store.get_summary().total_patents == size
        assert store.lookup_numbers(["CN000000000A1" if relations else "US000000000A1"]).iloc[0].title.startswith("solid")
        emit(name)
        if relations:
            for name in ("analyze_co_network", "analyze_citation_network",
                         "analyze_patent_valuation", "analyze_tech_roadmap"):
                start = perf_counter()
                result = await tool_registry.get_tool(name).run(store)
                assert result.provenance.input_record_count == size and not result.provenance.sampled
                if name == "analyze_co_network":
                    assert sum(edge["weight"] for edge in result.edges) == 100_000
                elif name == "analyze_citation_network":
                    assert result.result_metadata["internal_edge_count"] == 200_000
                    assert result.result_metadata["external_edge_count"] == 0
                elif name == "analyze_patent_valuation":
                    assert result.coverage["network_edges"] == 200_000
                    assert result.coverage["network_nodes"] == size
                else:
                    assert result.result_metadata["capability_name"] == "annual_theme_timeline"
                    assert len(result.data) == 25
                emit(name, status="passed", analyzed=result.provenance.analyzed_record_count, sampled=False)
            return
        for name, params in [
            ("analyze_patent_trend", {"chart_type": "yearly"}),
            ("analyze_country_distribution", {}),
            ("analyze_lifecycle", {}),
            ("analyze_ipc_distribution", {}),
        ]:
            start = perf_counter()
            result = await tool_registry.get_tool(name).run(store, **params)
            if name == "analyze_patent_trend":
                assert result.data == [dict(year=2000+i, count=len(range(i, size, 25))) for i in range(25)]
            elif name == "analyze_ipc_distribution":
                assert sum(map(sum, result.matrix)) == 2*size
            elif name == "analyze_lifecycle":
                assert sum(result.counts) == size
            else:
                assert sum(x["count"] for x in result.data) == size
            emit(name, status="passed")
        if extended:
            from tools.search_tool import prepare_lexical_index
            from tools.runtime import ResourceLimitError
            actions = [
                ("get_dataset_summary", {}),
                ("audit_trend_robustness", {}),
                ("analyze_entity_portfolio", {}),
                ("analyze_family_geography", {}),
                ("read_patent_details", {"patent_numbers": [f"US{i:09d}A1" for i in range(5)]}),
                ("analyze_clustering", {"n_clusters": 4}),
                ("analyze_tech_matrix", {}),
                ("analyze_concentration", {}),
                ("analyze_competitor_evolution", {}),
                ("search_gap_counterevidence", {"technology": "battery", "effect": "reliability"}),
                ("generate_wordcloud", {}),
                ("analyze_burst_terms", {}),
                ("analyze_yearly_keywords", {}),
                ("analyze_citation_network", {}),
                ("analyze_co_network", {}),
                ("analyze_patent_valuation", {}),
                ("analyze_tech_roadmap", {}),
                ("analyze_legal_status", {}),
                ("analyze_claim_elements", {}),
                ("index", {}),
                ("search_patents", {"query": "solid electrolyte", "top_k": 20}),
                ("audit_search_strategy", {"strategies": [{"query": "solid electrolyte"}, {"query": "battery"}]}),
            ]
            failed = []
            for name, params in actions:
                start = perf_counter()
                tool = None
                try:
                    if name == "index":
                        await asyncio.to_thread(prepare_lexical_index, store)
                        emit(name, status="passed")
                        continue
                    tool = tool_registry.get_tool(name)
                    if name == "analyze_burst_terms":
                        result = await _run_burst(tool, store, size)
                        if result is None:
                            emit(name, status="limited", reason=_BURST_GATE, expected=True)
                            continue
                    else:
                        result = await tool.run(store, **params)
                    assert result.provenance.input_record_count == size
                    if name == "audit_trend_robustness":
                        assert sum(result.data[0]["annual_counts"]) == size
                    elif name == "read_patent_details":
                        assert len(result.patents) == 5 and not result.provenance.sampled
                    elif name == "analyze_entity_portfolio":
                        assert result.data[0]["record_count"] == (size + 199) // 200
                    elif name == "analyze_family_geography":
                        assert result.data[1]["values"][0]["count"] == size
                    emit(name, status="passed", analyzed=result.provenance.analyzed_record_count,
                         sampled=result.provenance.sampled)
                except (ResourceLimitError, ValueError) as exc:
                    if tool is None or name == "analyze_burst_terms":
                        emit(name, status="failed", error=str(exc))
                        failed.append(name)
                    elif isinstance(exc, ResourceLimitError) or not tool.availability(store)["available"]:
                        emit(name, status="limited", reason=str(exc))
                        if name not in {"analyze_citation_network", "analyze_co_network", "analyze_patent_valuation",
                                        "analyze_tech_roadmap", "analyze_legal_status", "analyze_claim_elements"}:
                            failed.append(name)
                    else:
                        emit(name, status="failed", error=str(exc))
                        failed.append(name)
                except Exception as exc:
                    emit(name, status="failed", error=repr(exc))
                    failed.append(name)
            if failed:
                name = "extended"
                raise AssertionError(failed)
    except Exception as exc:
        emit(name, status="failed", error=str(exc))
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=300000)
    parser.add_argument("--output", type=Path, default=Path("capacity.jsonl"))
    parser.add_argument("--extended", action="store_true")
    parser.add_argument("--relations", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(args.records, Path(folder), args.output, args.extended, args.relations))

