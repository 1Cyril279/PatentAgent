"""Chinese and mixed-language clustering uses a multilingual-safe space."""

from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from engine.clustering import run_clustering_pipeline
from storage.datastore import PatentDataStore
from tools.clustering_tool import _stratified_sample, sampled_columns


def test_chinese_topics_are_separated_by_char_ngram_clustering():
    battery = [f"固态电池 固体电解质 锂离子 导电材料 {i}" for i in range(8)]
    robots = [f"工业机器人 机械臂 伺服控制 关节驱动 {i}" for i in range(8)]
    result = run_clustering_pipeline(
        battery + robots, n_clusters=2, vectorization_mode="char_ngram_tfidf",
    )
    battery_labels = result.labels[:8]
    robot_labels = result.labels[8:]
    assert max(battery_labels.count(0), battery_labels.count(1)) >= 7
    assert max(robot_labels.count(0), robot_labels.count(1)) >= 7
    assert battery_labels[0] != robot_labels[0]
    assert result.result_metadata["vectorization_mode"] == "char_ngram_tfidf"
    assert any("电池" in word for words in result.cluster_keywords.values() for word in words)


def test_stratified_sample_retains_rare_year_ipc_stratum():
    frame = pd.DataFrame([
        {"year": 2024, "ipc": "H01M", "patent_number": f"A{i}"} for i in range(20)
    ] + [{"year": 2010, "ipc": "C01B", "patent_number": "RARE"}])
    sampled = _stratified_sample(frame, 5)
    assert "RARE" in set(sampled["patent_number"])


@pytest.mark.parametrize("limit", [3000, 5000])
@pytest.mark.parametrize("extra", [-1, 0, 1, 512])
def test_projected_sample_preserves_legacy_ids_and_order(limit, extra, monkeypatch):
    size = limit + extra
    frame = pd.DataFrame({
        "patent_number": [f"P{i}" for i in range(size)],
        "year": 2010 + np.arange(size) % 15,
        "ipc": ["H01M;G02B" if i % 2 else "C10H" for i in range(size - 1)] + ["RARE"],
        "abstract": ["long text"] * size,
    }, index=np.arange(size) * 3 + 7)
    store = PatentDataStore(frame)
    projected = Mock(wraps=store.get_columns)
    monkeypatch.setattr(store, "get_columns", projected)
    actual = sampled_columns(store, limit, ["patent_number", "abstract"])
    expected = frame
    if size > limit:
        projected.assert_called_once_with(["year", "ipc"])
        work = frame.assign(stratum=frame.year.astype(str) + "|" + frame.ipc.str[:4])
        first = work.sample(frac=1, random_state=42).groupby("stratum", sort=True).head(1)
        rest = work.drop(index=first.index).sample(n=limit - len(first), random_state=42)
        expected = pd.concat([first, rest])
        assert f"P{size - 1}" in set(actual.patent_number)
    assert actual.patent_number.tolist() == expected.patent_number.tolist()


def test_more_strata_than_budget_and_sparse_cluster_titles():
    from engine.clustering import generate_cluster_title
    from engine.preprocessing import document_terms
    from sklearn.feature_extraction.text import TfidfVectorizer

    frame = pd.DataFrame({"year": [2024] * 20, "ipc": [f"A{i:03d}" for i in range(20)]})
    expected = frame.sample(frac=1, random_state=42).sample(n=7, random_state=42)
    assert _stratified_sample(frame, 7).ipc.tolist() == expected.ipc.tolist()
    texts = ["solar battery cathode"] * 6 + ["robot arm sensor"] * 6
    tfidf = TfidfVectorizer(analyzer=lambda text: document_terms(text, pos_filter=False), sublinear_tf=True)
    dense = tfidf.fit_transform(texts).toarray()
    result = run_clustering_pipeline(texts, n_clusters=2)
    for cid, title in result.cluster_titles.items():
        assert title == generate_cluster_title(
            dense[np.array(result.labels) == cid], tfidf.get_feature_names_out().tolist(), cid, dense,
        )
