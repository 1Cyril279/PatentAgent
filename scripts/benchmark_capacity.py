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


async def run(size, root, output):
    def emit(step, **values):
        row = dict(step=step, records=size, seconds=round(perf_counter()-start, 4),
                   peak_rss_mb=_peak_rss_mb(), **values)
        print(json.dumps(row), flush=True)
        with output.open("a", encoding="utf8") as f:
            print(json.dumps(row), file=f)
    def batches():
        for offset in range(0, size, 8192):
            yield _dataset(min(8192, size-offset), offset)._df
    start = perf_counter()
    emit("start", platform=platform.platform(), python=platform.python_version(),
         fixture="synthetic_benchmark_v1", batch_size=8192)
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
        assert store.lookup_numbers(["US000000000A1"]).iloc[0].title.startswith("solid")
        emit(name)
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
    except Exception as exc:
        emit(name, status="failed", error=str(exc))
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=300000)
    parser.add_argument("--output", type=Path, default=Path("capacity.jsonl"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        asyncio.run(run(args.records, Path(folder), args.output))

