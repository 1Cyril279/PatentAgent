"""Generate and ingest deterministic multilingual Google-format data in separate processes."""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from time import perf_counter


def generate(folder, size, repeat):
    digest = hashlib.sha256()
    with (folder / "sample.jsonl").open("xb") as output:
        for i in range(size):
            row = dict(publication_number=f"US-{i:09d}-A1", application_number=f"US{i:09d}",
                       family_id=f"F{i//3}", publication_date=(2000+i%25)*10000+101,
                       applicant=[f"Entity {i%200}"], ipc=[{"code": "H01M"}],
                       title_localized=[dict(language="en", text=f"Battery cell {i%101}"),
                                        dict(language="zh", text="电池单元")],
                       abstract_localized=[dict(language="en", text="Solid electrolyte. " * repeat)])
            data = (json.dumps(row, ensure_ascii=False) + "\n").encode()
            digest.update(data)
            output.write(data)
    print(json.dumps(dict(step="generate", records=size, sha256=digest.hexdigest(),
                          abstract_chars=19 * repeat, bytes=(folder / "sample.jsonl").stat().st_size)), flush=True)


async def measure(root, size):
    from scripts.benchmark_metrics import peak_rss_mb
    from patent_agent.application.services import DatasetImportService
    from storage.columnar import ParquetStore
    from tools import tool_registry

    def report(step):
        print(json.dumps(dict(step=step, records=size, seconds=round(perf_counter()-start, 4),
                              peak_rss_mb=peak_rss_mb(), disk_bytes=sum(
                                  p.stat().st_size for p in root.rglob("*") if p.is_file()))), flush=True)

    start = perf_counter()
    store = DatasetImportService().load_columnar(root)
    assert store.record_count == size
    assert store._import_report["records_detected"] == size
    receipt = store._import_report
    snapshot = store.snapshot()
    report("import")
    del store
    start = perf_counter()
    store = ParquetStore.open(root, receipt)
    assert snapshot == store.snapshot()
    report("reopen")
    for name in ("get_dataset_summary", "analyze_patent_trend", "analyze_ipc_distribution",
                 "analyze_lifecycle", "analyze_country_distribution", "analyze_entity_portfolio",
                 "analyze_family_geography"):
        start = perf_counter()
        params = {"chart_type": "yearly"} if name == "analyze_patent_trend" else {}
        result = await tool_registry.get_tool(name).run(store, **params)
        assert result.provenance.input_record_count == size
        if name == "analyze_patent_trend":
            assert result.data == [dict(year=2000+i, count=len(range(i, size, 25))) for i in range(25)]
        if name == "analyze_ipc_distribution":
            assert sum(map(sum, result.matrix)) == size
        if name == "analyze_entity_portfolio":
            assert result.data[0]["record_count"] == (size + 199)//200
        if name == "analyze_family_geography":
            assert result.data[1]["values"][0]["count"] == size
        report(name)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=1000)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--generate", type=Path)
    args = parser.parse_args()
    if args.generate:
        generate(args.generate, args.records, args.repeat)
    else:
        with tempfile.TemporaryDirectory() as path:
            subprocess.run([sys.executable, "-m", "scripts.benchmark_import", "--generate", path,
                            "--repeat", str(args.repeat), "--records", str(args.records)], check=True)
            asyncio.run(measure(Path(path), args.records))

