"""NLP 文本分析 — 词频、关键词、突发词检测"""

from collections import Counter, defaultdict

import pandas as pd

from engine.preprocessing import KeywordStatistics, term_reader
from engine.preprocessing import STOP_WORDS, detect_language, tokenize_text, filter_stopwords  # noqa: F401
from models.analysis_results import WordFreqResult, YearlyKeywordsResult, BurstTermResult


def compute_word_frequency(texts: list[str],
                           stopwords: set[str] | None = None,
                           top_n: int = 100) -> WordFreqResult:
    """文档感知术语统计 — DF 为主，同时公开 TF 与文档占比。"""
    return word_frequency_batches([texts], stopwords, top_n)


def word_frequency_batches(batches, stopwords=None, top_n=100):
    read = term_reader(stopwords)
    counts = KeywordStatistics()
    population = 0
    for texts in batches:
        population += len(texts)
        for text, count in Counter(str(t) for t in texts if t).items():
            counts.add(read(text), count)
    if not population:
        return WordFreqResult(result_type="word_freq", data=[])
    data = [{**item, "count": item["document_frequency"]} for item in counts.ranked(top_n)]
    return WordFreqResult(
        result_type="word_freq", data=data,
        result_metadata={"metric": "document_frequency", "document_count": population},
    )


def compute_yearly_keywords(df: pd.DataFrame,
                            text_col: str = 'title',
                            top_n: int = 10) -> YearlyKeywordsResult:
    """逐年 Top 关键词"""
    return yearly_keyword_batches([df], text_col, top_n)


def yearly_keyword_batches(batches, text_col="title", top_n=10):
    read = term_reader()
    yearly_documents = defaultdict(KeywordStatistics)
    for batch in batches:
        if "year" not in batch or text_col not in batch:
            continue
        for year, texts in batch.groupby("year", sort=False)[text_col]:
            for text, count in Counter(str(t) for t in texts if t is not pd.NA and t).items():
                yearly_documents[int(year)].add(read(text), count)

    result = {}
    for year in sorted(yearly_documents.keys()):
        stats = yearly_documents[year].ranked(top_n)
        result[year] = [
            [item["word"], item["document_frequency"]] for item in stats
        ]

    return YearlyKeywordsResult(
        result_type="yearly_keywords", data=result,
        result_metadata={
            "metric": "document_frequency",
            "documents_by_year": {
                year: items.documents for year, items in sorted(yearly_documents.items())
            },
        },
    )


def compute_burst_terms(yearly_texts: dict[int, str],
                        stopwords: set[str] | None = None,
                        top_n: int = 20,
                        min_support: int | None = None) -> BurstTermResult:
    """近期增长分数（非 Kleinberg Burst）。

    输入值可为年度文档列表或兼容旧调用的合并字符串。分数使用文档频率、
    最小支持度和加性平滑，降低只出现一两次的伪热点。
    """
    batches = ((year, value if isinstance(value, list) else [str(value)])
               for year, value in yearly_texts.items())
    return burst_term_batches(batches, stopwords, top_n, min_support)


def burst_term_batches(batches, stopwords=None, top_n=20, min_support=None):
    """Merge per-year counts, then determine support and the time split globally."""
    read = term_reader(stopwords, min_len=3)
    frequencies = defaultdict(Counter)
    documents = Counter()
    for year, texts in batches:
        per_year = frequencies[year]
        for text, count in Counter(str(t) for t in texts if t).items():
            documents[year] += count
            for word in set(read(text)):
                per_year[word] += count
    years = sorted(frequencies)
    if len(years) < 3:
        print("[跳过] 年份不足，无法检测突发词（至少需要3年数据）")
        return BurstTermResult(result_type="burst_terms", data=[])

    recent_size = max(1, len(years) // 3)
    early_years = years[:-recent_size]
    late_years = years[-recent_size:]

    def document_frequency(selected_years):
        counts = Counter()
        for year in selected_years:
            counts.update(frequencies[year])
        return counts, sum(documents[year] for year in selected_years)

    early_counts, early_docs = document_frequency(early_years)
    late_counts, late_docs = document_frequency(late_years)
    total_docs = early_docs + late_docs
    threshold = min_support or max(3, int(total_docs * 0.002))
    alpha = 1.0

    scores = []
    for word in early_counts.keys() | late_counts.keys():
        support = early_counts.get(word, 0) + late_counts.get(word, 0)
        if support < threshold:
            continue
        ef = early_counts.get(word, 0) / max(early_docs, 1) * 1000
        lf = late_counts.get(word, 0) / max(late_docs, 1) * 1000
        baseline = (early_counts.get(word, 0) + alpha) / (early_docs + 2 * alpha)
        recent = (late_counts.get(word, 0) + alpha) / (late_docs + 2 * alpha)
        burst = round(recent / baseline, 2)
        scores.append({
            "term": word,
            "burst": burst,
            "support": support,
            "early_freq": round(ef, 2),
            "late_freq": round(lf, 2),
        })

    scores.sort(key=lambda item: (-item["burst"], -item["support"], item["term"]))
    return BurstTermResult(
        result_type="burst_terms", data=scores[:top_n],
        methodology="近期/历史文档频率比（加性平滑、最小支持度）；不是 Kleinberg Burst。",
        result_metadata={
            "history_years": early_years, "recent_years": late_years,
            "minimum_document_support": threshold,
        },
    )
