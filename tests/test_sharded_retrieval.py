"""Compare the bounded disk path with the fitted full-corpus lexical baseline."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pandas as pd
import pytest

from patent_agent.application.retrieval_validation import evaluate_rankings
from retrieval import sharded
from storage.datastore import PatentDataStore
from tools import search_tool
from tools.runtime import ResourceLimitError


class DiskView(PatentDataStore):
    disk_backed = True

    def get_all(self):
        raise AssertionError("a disk search must not read the full table")

    def take_rows(self, positions, columns=None):
        assert columns and len(positions) <= 20
        return super().take_rows(positions, columns)


def corpus(n=1201):
    return pd.DataFrame([{
        "patent_number": f"US{n-i:07}A1", "title": f"sensor battery unique{i}",
        "abstract": "rare ceramic" if i == 17 else "green motor " * (i % 3 + 1) + f"signal t{i % 73}",
        "publication_date": f"{2000+i % 10}-01-01", "ipc": "H01M" if i % 2 else "G01D",
        "cpc_codes": "A23B;H01M" if i % 4 else "G01D", "applicants": f"Acme (R&D) {i % 7}",
    } for i in range(n)])


def test_shards_preserve_global_vocabulary_cutoff_idf_and_rank(monkeypatch):
    monkeypatch.setattr(sharded, "_VOCABULARY_BUFFER", 140)
    rows = corpus()
    original = search_tool._get_searcher(PatentDataStore(rows))
    disk = DiskView(rows)
    actual = sharded.ShardedLexicalSearcher(disk, search_tool._row_to_pseudo_patent, batch_size=71)
    wanted = original.vector_store._embedder.vectorizer
    assert set(wanted.vocabulary_) == set(actual.model.vocabulary_)
    expected_ids, actual_ids = {}, {}
    for query in ("sensor green signal battery", "outofvocabulary", "rare ceramic", "unique399 t4"):
        old = original.hybrid_search(query)
        new = actual.hybrid_search(query)
        assert old == new
        expected_ids[query] = [p.patent_number for p in old]
        actual_ids[query] = [p.patent_number for p in new]
    labels = {q: {ids[0]: 2, ids[10]: 1} for q, ids in expected_ids.items()}
    assert evaluate_rankings(actual_ids, labels) == evaluate_rankings(expected_ids, labels)


@pytest.mark.parametrize("cpc", [None, ["h01"], ["missing"]])
def test_filtered_lexical_matches_scoped_corpus(cpc):
    rows = corpus(143)
    kwargs = dict(query="ceramic battery", top_k=7, ipc_filter=["H01M"],
                  year_start=2004, cpc_filter=cpc, applicant_filter="(R&D)")
    run = search_tool.SearchTool().execute
    old = asyncio.run(run(PatentDataStore(rows), **kwargs))
    new = asyncio.run(run(DiskView(rows), **kwargs))
    assert new.patents == old.patents


def test_index_build_is_shared_and_failed_attempt_is_retryable(monkeypatch):
    disk = DiskView(corpus(40))
    original = search_tool._build_searcher
    started, release = Event(), Event()
    builds = []

    def blocked(*args):
        builds.append(1)
        if len(builds) == 1:
            raise RuntimeError("simulated failure")
        started.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(search_tool, "_build_searcher", blocked)
    monkeypatch.setattr(search_tool, "_BACKGROUND_THRESHOLD", 5)
    with pytest.raises(RuntimeError, match="simulated failure"):
        search_tool.prepare_lexical_index(disk)
    with ThreadPoolExecutor(max_workers=3) as pool:
        calls = [pool.submit(search_tool.prepare_lexical_index, disk) for _ in range(3)]
        try:
            assert started.wait(5)
            monkeypatch.setattr(search_tool, "_WAIT_SECONDS", 0)
            with pytest.raises(ResourceLimitError, match="索引构建进度"):
                search_tool._get_searcher(disk)
        finally:
            release.set()
        assert calls[0].result() is calls[1].result() is calls[2].result()
        assert len(builds) == 2


def test_read_details_preserves_legacy_order_without_expanding_store():
    rows = corpus(25)
    numbers = [rows.patent_number[i] for i in (9, 3, 9, 0, 18, 21)]
    read = search_tool.ReadPatentDetailsTool().execute
    assert asyncio.run(read(DiskView(rows), patent_numbers=numbers)) == asyncio.run(
        read(PatentDataStore(rows), patent_numbers=numbers),
    )


def test_scoped_index_retry_rebinds_to_new_view(tmp_path, monkeypatch):
    import gc
    import weakref
    from storage.columnar import ParquetStore

    root = ParquetStore.build(tmp_path, [corpus(100)], "synthetic_benchmark", {})
    old = root.filtered_by_scope({"ipc_prefixes": ["H01M"]})
    started, release = Event(), Event()
    original = search_tool._build_searcher
    builds = []

    def blocked(*args):
        builds.append(1)
        started.set()
        assert release.wait(5)
        return original(*args)

    monkeypatch.setattr(search_tool, "_build_searcher", blocked)
    monkeypatch.setattr(search_tool, "_BACKGROUND_THRESHOLD", 1)
    monkeypatch.setattr(search_tool, "_WAIT_SECONDS", 0)
    try:
        with pytest.raises(ResourceLimitError, match="索引构建进度"):
            search_tool._get_searcher(old)
        assert started.wait(3)
    finally:
        release.set()
    view = root.filtered_by_scope({"ipc_prefixes": ["H01M"]})
    recovered = search_tool.prepare_lexical_index(view)
    old_ref = weakref.ref(old)
    del old
    search_tool._index_worker.submit(lambda: None).result()
    gc.collect()
    assert old_ref() is None
    assert recovered.hybrid_search("ceramic battery")
    assert len(builds) == 1
    reverse = view._scope_view(view._df.iloc[::-1], view.record_count)
    search_tool.prepare_lexical_index(reverse)
    search_tool._get_searcher(view, cpc=("H01",), wait_ready=True)
    other = ParquetStore.open(tmp_path, root._import_report)
    search_tool.prepare_lexical_index(other.filtered_by_scope({"ipc_prefixes": ["H01M"]}))
    assert len(builds) == 4
    root_ref = weakref.ref(root)
    del root
    gc.collect()
    assert root_ref() is None
