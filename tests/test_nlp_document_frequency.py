"""Keyword tools must count patent documents rather than repeated tokens."""

import asyncio
from unittest.mock import Mock

import pandas as pd

from engine.nlp import compute_word_frequency, compute_yearly_keywords
from engine.preprocessing import filter_english_nouns


def test_word_frequency_counts_each_document_once():
    result = compute_word_frequency([
        "battery battery battery battery",
        "battery motor",
    ], top_n=20)
    battery = next(item for item in result.data if item["word"] == "battery")
    assert battery["count"] == 2
    assert battery["document_frequency"] == 2
    assert battery["term_frequency"] == 5
    assert battery["document_ratio"] == 1.0
    assert result.result_metadata["metric"] == "document_frequency"


def test_yearly_keywords_use_document_frequency():
    frame = pd.DataFrame({
        "year": [2024, 2024],
        "title": ["battery battery battery", "battery motor"],
    })
    result = compute_yearly_keywords(frame, top_n=10)
    values = dict(result.data[2024])
    assert values["battery"] == 2
    assert result.result_metadata["documents_by_year"][2024] == 2


def test_mixed_chinese_english_terms_are_retained():
    result = compute_word_frequency([
        "固态电池 solid battery electrolyte",
        "固态电池 battery material",
    ], top_n=30)
    terms = {item["word"] for item in result.data}
    assert any("电池" in term for term in terms)
    assert "battery" in terms


def test_missing_nltk_model_does_not_download(monkeypatch):
    import nltk

    def missing(*_args, **_kwargs):
        raise LookupError("missing")

    monkeypatch.setattr(nltk.data, "find", missing)
    monkeypatch.setattr(
        nltk, "download",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network download")),
    )
    assert filter_english_nouns(["battery", "configured"]) == ["battery"]


def test_phrase_support_spans_batches_and_template_cache_is_local(monkeypatch):
    from engine import preprocessing
    from engine.nlp import word_frequency_batches

    tokenize = Mock(wraps=preprocessing.tokenize_text)
    monkeypatch.setattr(preprocessing, "tokenize_text", tokenize)
    batches = [["battery electrode", "motor"], ["battery electrode", ""]]
    accumulated = word_frequency_batches(batches)
    assert accumulated.result_metadata["document_count"] == 4
    phrase = next(row for row in accumulated.data if row["word"] == "battery_electrode")
    assert phrase["count"] == 2 and phrase["document_ratio"] == round(2 / 3, 6)
    assert tokenize.call_count == 2
    filtered = word_frequency_batches(batches, stopwords={"electrode"})
    assert all("electrode" not in row["word"] for row in filtered.data)
    assert tokenize.call_count == 4


def test_nlp_tools_consume_only_batched_fields_and_keep_document_boundaries():
    from engine.nlp import compute_burst_terms
    from storage.datastore import PatentDataStore
    from tools import tool_registry

    class BatchedStore(PatentDataStore):
        def iter_batches(self, columns):
            assert columns and "description" not in columns
            yield from super().iter_batches(columns, batch_size=2)

        def get_all(self):
            raise AssertionError("full frame access")

        get_columns = get_all

    source = pd.DataFrame({
        "patent_number": [f"P{i}" for i in range(12)],
        "title": ["battery battery", "solid motor", "固态电池", "battery electrode"] * 3,
        "abstract": ["sensor", "motor", "electrode sensor"] * 4,
        "year": [2020, 2021, 2022] * 4,
        "description": ["ignored"] * 12,
    })
    store = BatchedStore(source)
    combined = source.title + " " + source.abstract
    expected = {
        "generate_wordcloud": compute_word_frequency(source.title.tolist()),
        "analyze_yearly_keywords": compute_yearly_keywords(source),
        "analyze_burst_terms": compute_burst_terms(combined.groupby(source.year).apply(list).to_dict()),
    }
    for name, result in expected.items():
        actual = asyncio.run(tool_registry.get_tool(name).execute(store))
        assert actual.model_dump() == result.model_dump()
