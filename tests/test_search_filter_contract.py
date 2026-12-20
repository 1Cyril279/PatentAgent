"""Structured search scope must be applied before relevance truncation."""

from types import SimpleNamespace

import numpy as np
import pandas as pd

from retrieval.search import PatentSearcher
from retrieval.vector_store import InMemoryVectorStore
from storage.datastore import PatentDataStore


class _KeywordEmbedder:
    def embed(self, texts):
        return np.array([
            [str(text).lower().count("battery"), str(text).lower().count("motor")]
            for text in texts
        ], dtype=np.float32)


def _patent(number, title, year, applicant, ipc):
    return SimpleNamespace(
        patent_number=number,
        title=title,
        abstract=title,
        claims=[],
        publication_date=f"{year}-01-01",
        applicants=[applicant],
        ipc_codes=[ipc],
    )


def _searcher():
    patents = [
        _patent("OLD-1", "battery battery battery", 2020, "Acme (R&D)", "H01M"),
        _patent("NEW-1", "battery", 2024, "Beta Corp", "H01M"),
        _patent("MOTOR-1", "motor", 2024, "Acme (R&D)", "H02K"),
    ]
    frame = pd.DataFrame({
        "patent_number": [p.patent_number for p in patents],
        "title": [p.title for p in patents],
        "abstract": [p.abstract for p in patents],
        "publication_date": [p.publication_date for p in patents],
        "date": [p.publication_date for p in patents],
        "applicants": [";".join(p.applicants) for p in patents],
        "inventors": ["I1", "I2", "I3"],
        "ipc": [";".join(p.ipc_codes) for p in patents],
    })
    store = PatentDataStore(frame)
    vector_store = InMemoryVectorStore(embedder=_KeywordEmbedder())
    vector_store.build_index(patents)
    return PatentSearcher(vector_store=vector_store, patent_store=store)


def test_inmemory_search_applies_year_filter_before_top_k():
    results = _searcher().hybrid_search(
        "battery", top_k=1, year_range=(2024, 2024),
    )
    assert [item.patent_number for item in results] == ["NEW-1"]


def test_inmemory_search_preserves_and_filters_applicants():
    results = _searcher().hybrid_search(
        "battery", top_k=10, applicant_filter="Beta",
    )
    assert [item.patent_number for item in results] == ["NEW-1"]
    assert results[0].applicants == ["Beta Corp"]


def test_applicant_filter_is_literal_not_regex():
    results = _searcher().hybrid_search(
        "battery", top_k=10, applicant_filter="Acme (R&D)",
    )
    assert {item.patent_number for item in results} == {"OLD-1", "MOTOR-1"}


def test_ipc_filter_happens_before_top_k():
    results = _searcher().hybrid_search(
        "motor", top_k=1, ipc_filter=["H01M"],
    )
    assert [item.patent_number for item in results] == ["NEW-1"]


def test_empty_structured_scope_returns_no_results():
    assert _searcher().hybrid_search(
        "battery", top_k=10, applicant_filter="Missing Entity",
    ) == []


def test_repeated_cpc_search_releases_temporary_store_indexes():
    import asyncio
    import gc
    from tools.search_tool import SearchTool, _get_searcher, _searcher_cache

    store = PatentDataStore(pd.DataFrame([
        {"patent_number": "P1", "title": "device", "abstract": "device alpha", "cpc_codes": "A01B"},
        {"patent_number": "P2", "title": "device", "abstract": "device beta", "cpc_codes": "B02C"},
    ]))
    original_searcher = _get_searcher(store)
    gc.collect()
    before = set(map(id, _searcher_cache))
    for _ in range(3):
        result = asyncio.run(SearchTool().run(store, query="device", cpc_filter=["A01B"]))
        assert [row["patent_number"] for row in result.patents] == ["P1"]
        gc.collect()
        assert set(map(id, _searcher_cache)) == before
    assert _get_searcher(store) is original_searcher


def test_membership_compiles_once_and_preserves_ties_and_deletions():
    class AllowList(list):
        scans = 0

        def __iter__(self):
            self.scans += 1
            return super().__iter__()

        def __contains__(self, value):
            raise AssertionError("must compile membership before scoring rows")

    index = InMemoryVectorStore(embedder=_KeywordEmbedder())
    patents = [_patent(f"P{i:03}", "battery", 2020, "Acme", "H01M") for i in reversed(range(100))]
    patents.append(_patent("P001", "battery battery", 2021, "Acme", "H01M"))
    index.build_index(patents)
    index.mark_deleted(["P002"])
    for count in (0, 1, 50, 100):
        ids = AllowList(f"P{i:03}" for i in range(count))
        filters = {"patent_number": {"$in": ids}}
        results = index.search("motor", top_k=10, filters=filters)
        assert ids.scans == 1 and filters["patent_number"]["$in"] is ids
        expected = sorted((p.patent_number, p.title) for p in patents
                          if int(p.patent_number[1:]) < count and p.patent_number != "P002")
        assert [(r.patent_number, r.title) for r in results] == expected[:10]
        assert all(r.relevance_score == 0.0 for r in results)
