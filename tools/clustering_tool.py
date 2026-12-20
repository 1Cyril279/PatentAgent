"""Tool: 专利聚类分析（对应书第5、7章）"""

from tools.base import Tool, tool_registry
from storage.datastore import PatentDataStore
from models.analysis_results import ClusteringResult
from patent_agent.domain import AlgorithmExecution


class ClusteringTool(Tool):
    name = "analyze_clustering"
    description = (
        "对专利文本进行聚类分析，自动发现技术主题群组。"
        "使用 TF-IDF 空间 K-means 聚类，为每个簇生成关键技术关键词。"
        "适用于用户询问'聚类'、'技术主题'、'分组'、'技术方向'等关键词。"
    )
    parameters = {
        "n_clusters": {
            "type": "integer",
            "description": "聚类数量；不填时用 silhouette 与稳定性自动选择。",
            "minimum": 2,
            "maximum": 20,
        },
        "vectorization_mode": {
            "type": "string",
            "enum": ["char_ngram_tfidf", "segmented_word_tfidf"],
            "default": "char_ngram_tfidf",
            "description": "默认字符 n-gram，适合中文和混合语种；分词词项模式用于领域词典已校准的语料。",
        },
    }
    required_fields = ("title", "abstract")
    methodology = "默认字符 n-gram TF-IDF 空间 K-means；采用固定种子的多次随机样本初始化，标签使用分词词项与 Tseng CC0.5；未指定 k 时以 silhouette 与 ARI 稳定性选择。"
    evidence_level = "paper_method_with_engineering_selection"

    async def execute(self, storage: PatentDataStore,
                      n_clusters: int = None,
                      vectorization_mode: str = "char_ngram_tfidf") -> ClusteringResult:
        from engine.clustering import run_clustering_pipeline

        size = storage.record_count
        df_sample = sampled_columns(storage, 3000, [
            'title', 'abstract', 'patent_number', 'year', 'applicants',
        ])
        n_sample = len(df_sample)
        texts = (df_sample['title'].fillna('') + ' ' + df_sample['abstract'].fillna('')).tolist()

        result = run_clustering_pipeline(
            texts,
            n_clusters=n_clusters,
            vectorization_mode=vectorization_mode,
        )
        result.record_ids = df_sample.get('patent_number', '').fillna('').astype(str).tolist()
        representatives: dict[int, list[dict]] = {}
        profiles: dict[int, dict] = {}
        for row, cluster_id in zip(df_sample.itertuples(index=False), result.labels, strict=True):
            cluster_id = int(cluster_id)
            profile = profiles.setdefault(cluster_id, {
                "record_count": 0, "year_distribution": {},
                "top_applicants": {},
            })
            profile["record_count"] += 1
            year = str(getattr(row, "year", "") or "unknown")
            profile["year_distribution"][year] = profile["year_distribution"].get(year, 0) + 1
            for applicant in str(getattr(row, "applicants", "") or "").split(";"):
                applicant = applicant.strip()
                if applicant:
                    profile["top_applicants"][applicant] = profile["top_applicants"].get(applicant, 0) + 1
            items = representatives.setdefault(int(cluster_id), [])
            if len(items) >= 3:
                continue
            items.append({
                "patent_number": str(getattr(row, "patent_number", "")),
                "title": str(getattr(row, "title", ""))[:160],
            })
        result.representative_patents = representatives
        for cluster_id, profile in profiles.items():
            profile["share"] = round(profile["record_count"] / max(1, len(df_sample)), 6)
            profile["year_distribution"] = [
                {"year": year, "count": count}
                for year, count in sorted(profile["year_distribution"].items())
            ]
            profile["top_applicants"] = [
                {"applicant": applicant, "count": count}
                for applicant, count in sorted(
                    profile["top_applicants"].items(),
                    key=lambda item: (-item[1], item[0]),
                )[:10]
            ]
        result.cluster_profiles = profiles
        result.result_metadata.update({
            "sample_size": n_sample, "population_size": size,
            "sampled": size > n_sample,
            "sampling_method": "year_ipc_stratified_seed_42" if size > n_sample else "none",
        })
        result.algorithm_execution = AlgorithmExecution(
            algorithm_id=(
                "multilingual_char_ngram_kmeans_cc05"
                if vectorization_mode == "char_ngram_tfidf"
                else "segmented_word_tfidf_kmeans_cc05"
            ),
            algorithm_version="3.2" if vectorization_mode == "char_ngram_tfidf" else "1.2",
            mode_requested=vectorization_mode,
            mode_used=vectorization_mode,
            parameters={"n_clusters": n_clusters},
        )
        if size > n_sample:
            result.warnings.append(f"聚类使用固定随机种子抽样 {n_sample:,}/{size:,} 件。")

        return result


tool_registry.register(ClusteringTool())


def sampled_columns(storage, limit, columns):
    """Select row positions on narrow columns before loading patent text."""
    if storage.record_count <= limit:
        return storage.get_columns(columns)
    strata = storage.get_columns(["year", "ipc"])
    indices = _stratified_positions(strata, limit)
    return storage.take_rows(indices, columns).reset_index(drop=True)


def _stratified_positions(df, limit):
    """Use the seed-42 permutation in scope order, independently of source labels."""
    import numpy as np
    import pandas as pd

    years = df['year'].fillna('unknown').astype(str) if 'year' in df else pd.Series('unknown', index=df.index)
    codes = df['ipc'].fillna('').astype(str) if 'ipc' in df else pd.Series('', index=df.index)
    ipc = codes.map(lambda value: value.partition(';')[0][:4])
    strata = (years + '|' + ipc).reset_index(drop=True)
    first = strata.sample(frac=1, random_state=42).drop_duplicates()
    if len(first) >= limit:
        return first.sample(n=limit, random_state=42).index.to_numpy()
    remaining = strata.drop(index=first.index)
    extra = remaining.sample(n=limit - len(first), random_state=42)
    return np.concatenate([first.index.to_numpy(), extra.index.to_numpy()])


def _stratified_sample(df, limit: int):
    if len(df) <= limit:
        return df.copy()
    return df.iloc[_stratified_positions(df, limit)].reset_index(drop=True)
