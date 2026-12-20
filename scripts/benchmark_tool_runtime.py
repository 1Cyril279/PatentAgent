#!/usr/bin/env python3
"""Repeatable PA-016 runtime baseline for large patent datasets.

The default exercises 100k records. Use --records for a quick smoke run. The
JSON report is intentionally machine-readable so releases can compare it with
an earlier artifact instead of relying on an anecdotal timing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import sys
from pathlib import Path
from scripts.benchmark_metrics import peak_rss_mb as _peak_rss_mb
import subprocess
import time

import pandas as pd

os.environ.setdefault("LOKY_MAX_CPU_COUNT", str(min(4, os.cpu_count() or 1)))

from storage.datastore import PatentDataStore
from tools import tool_registry
from tools.runtime import observer


def _node_version() -> str:
    try:
        return subprocess.run(
            ["node", "--version"], check=True, capture_output=True, text=True,
            timeout=5,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _dataset(size: int, offset=0) -> PatentDataStore:
    topics = (
        "solid electrolyte battery thermal safety",
        "robot optical sensor control system",
        "wireless communication antenna coding",
        "solar cell semiconductor efficiency",
    )
    records = []
    for index in range(offset, offset + size):
        topic = topics[index % len(topics)]
        year = 2000 + index % 25
        records.append({
            "patent_number": f"US{index:09d}A1",
            "publication_date": f"{year}-01-{index % 28 + 1:02d}",
            "date": f"{year}-01-{index % 28 + 1:02d}",
            "year": year,
            "title": f"{topic} apparatus {index % 97}",
            "abstract": (
                f"NOVELTY {topic}; USE industrial energy application; "
                f"ADVANTAGE improved reliability group {index % 31}"
            ),
            "ipc": ("H01M" if index % 2 == 0 else "G01D") + ";H02J",
            "applicants": f"Entity {index % 200}",
            "family_id": f"F{index // 3}",
        })
    store = PatentDataStore(pd.DataFrame.from_records(records))
    store._adapter_name = "synthetic_benchmark"
    return store


def _event(name, status, **details):
    line = json.dumps(dict(name=name, status=status, **details))
    print(line, file=sys.stderr, flush=True)
    if path := os.environ.get("PATENTAGENT_BENCHMARK_LOG"):
        with open(path, "a", encoding="utf8") as handle:
            print(line, file=handle)


async def _observe(name, awaitable):
    started = time.perf_counter()
    phases = {}
    token = observer.set(lambda key, value: phases.update({key: phases.get(key, 0) + value}))
    status = "success"
    _event(name, "start")
    try:
        return await awaitable
    except BaseException as exc:
        status = type(exc).__name__
        raise
    finally:
        observer.reset(token)
        _event(name, status, seconds=time.perf_counter() - started, phases=phases,
               peak_rss_mb=_peak_rss_mb())


async def _timed(name: str, awaitable) -> dict:
    started = time.perf_counter()
    before = _peak_rss_mb()
    result = await _observe(name, awaitable)
    return {
        "name": name,
        "elapsed_seconds": round(time.perf_counter() - started, 4),
        "peak_rss_mb": _peak_rss_mb(),
        "peak_rss_delta_mb": round(max(0, _peak_rss_mb() - before), 2),
        "result_type": getattr(result, "result_type", type(result).__name__),
    }


async def _run(size: int, extended=False) -> list[dict]:
    store = _dataset(size)
    results = []
    results.append(await _timed(
        "lexical_search",
        tool_registry.get_tool("search_patents").run(
            store, query="solid electrolyte", top_k=20,
        ),
    ))
    results.append(await _timed(
        "clustering",
        tool_registry.get_tool("analyze_clustering").run(
            store, n_clusters=4,
        ),
    ))
    results.append(await _timed(
        "technology_effect_matrix",
        tool_registry.get_tool("analyze_tech_matrix").run(store, top_n=20),
    ))
    async def trends(variants):
        tool = tool_registry.get_tool("analyze_patent_trend")
        calls = [_observe(f"trend_{idx}", tool.run(store, chart_type="yearly", **params))
                 for idx, params in enumerate(variants)]
        output = await asyncio.gather(*calls)
        for params, result in zip(variants, output, strict=True):
            expected = [{"year": year, "count": len(range(year - 2000, size, 25))}
                        for year in range(params.get("year_start", 2000), 2025)]
            if result.data != expected:
                raise AssertionError("synthetic annual counts changed")
            if not params and result.result_metadata["evidence_bins"] != output[0].result_metadata["evidence_bins"]:
                raise AssertionError("concurrent membership differs")
        return output

    results.append(await _timed("four_tool_concurrency", trends([{} for _ in range(4)])))
    if extended:
        results.append(await _timed("single", trends([{}])))
        results.append(await _timed("mixed", trends([{"year_start": 2000+i} for i in range(4)])))
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--records", type=int, default=100_000)
    parser.add_argument("--output", default="")
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    if args.records < 100:
        parser.error("--records must be at least 100")
    started = time.perf_counter()
    results = asyncio.run(_run(args.records, args.extended))
    report = {
        "schema_version": 1,
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_cpu_count": os.cpu_count(),
            "python_version": platform.python_version(),
            "node_version": _node_version(),
        },
        "record_count": args.records,
        "benchmarks": results,
        "total_elapsed_seconds": round(time.perf_counter() - started, 4),
        "final_peak_rss_mb": _peak_rss_mb(),
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
