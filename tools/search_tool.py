"""Tool: stable lexical retrieval plus an explicit multilingual beta mode."""

import hashlib
import json
from copy import copy
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, wait
from threading import BoundedSemaphore, Lock
import time
from tools.base import Tool, tool_registry
from tools.runtime import ResourceLimitError, checkpoint
from storage.datastore import PatentDataStore
from models.analysis_results import PatentSearchResult, PatentDetailsResult
from patent_agent.domain import AlgorithmExecution
from weakref import WeakKeyDictionary, proxy


SYNONYM_GROUPS = [("电池", "battery"), ("固态电池", "solid state battery"), ("石墨烯", "graphene"), ("太阳能", "solar"), ("传感器", "sensor"), ("半导体", "semiconductor")]


class SearchTool(Tool):
    name = "search_patents"
    description = (
        "使用标题与摘要的 TF-IDF 词项相似度检索相关专利，"
        "支持按年份、IPC分类、申请人过滤；不等同于语义嵌入或查全检索。"
    )
    parameters = {
        "synonym_expansion": {"type":"boolean","default":False},
        "cpc_filter": {"type":"array","items":{"type":"string"},"maxItems":50},
        "query": {
            "type": "string",
            "description": "自然语言检索描述，如'固态电池电解质材料'",
            "required": True,
        },
        "top_k": {
            "type": "integer",
            "description": "返回结果数量。默认 20。",
            "default": 20,
            "minimum": 1,
            "maximum": 100,
        },
        "year_start": {
            "type": "integer",
            "description": "起始年份过滤",
        },
        "year_end": {
            "type": "integer",
            "description": "结束年份过滤",
        },
        "ipc_filter": {
            "type": "array", "items": {"type": "string"},
            "description": "IPC 小类/主组过滤，如 H01M",
        },
        "applicant_filter": {
            "type": "string", "description": "申请人名称关键词过滤",
        },
        "retrieval_mode": {
            "type": "string",
            "enum": ["lexical", "multilingual_hybrid_beta"],
            "description": "默认 lexical；显式选择 multilingual_hybrid_beta 才会加载本地多语言模型。",
            "default": "lexical",
        },
    }
    required_fields = ("title", "abstract", "patent_number")
    methodology = "标题与摘要的 TF-IDF 混合检索；结果是相关性筛查，不等同于查全检索。"
    evidence_level = "engineering_approximation"

    async def execute(self, storage: PatentDataStore,
                      query: str = "",
                      top_k: int = 20,
                      year_start: int = None,
                      year_end: int = None,
                      ipc_filter: list[str] = None,
                      applicant_filter: str = None,
                      retrieval_mode: str = "lexical",
                      synonym_expansion: bool = False, cpc_filter: list[str] = None) -> PatentSearchResult:
        """Run the stable lexical baseline or explicitly selected beta."""
        original_query = query
        expansion_terms = []
        if synonym_expansion:
            for terms in SYNONYM_GROUPS:
                if any(term.casefold() in query.casefold() for term in terms):
                    expansion_terms.extend(term for term in terms if term.casefold() not in query.casefold())
            query = " ".join([query, *expansion_terms])
        disk_cpc = None
        if cpc_filter and getattr(storage, "disk_backed", False):
            disk_cpc = tuple(sorted({str(code).upper().strip() for code in cpc_filter if str(code).strip()}))
        elif cpc_filter:
            frame = storage.get_all()
            prefixes = tuple(str(code).upper().strip() for code in cpc_filter if str(code).strip())
            mask = frame.get("cpc_codes", __import__("pandas").Series("", index=frame.index)).fillna("").astype(str).map(
                lambda value: any(code.strip().upper().startswith(prefixes) for code in value.split(";") if code.strip()))
            filtered = storage.filtered()
            filtered._df = frame.loc[mask].copy()
            storage = filtered
        year_range = None
        if year_start or year_end:
            year_range = (year_start or 1900, year_end or 2100)
        search_args = dict(
            query=query, top_k=top_k, year_range=year_range,
            ipc_filter=ipc_filter, applicant_filter=applicant_filter,
        )
        warnings: list[str] = []
        started = time.perf_counter()
        mode_used = retrieval_mode
        def searcher(mode):
            if disk_cpc is not None:
                return _get_searcher(storage, mode, cpc=disk_cpc)
            return _get_searcher(storage, mode)

        lexical_searcher = searcher("lexical")
        if retrieval_mode == "multilingual_hybrid_beta":
            try:
                semantic_searcher = searcher("multilingual_vector_beta")
                lexical = lexical_searcher.hybrid_search(**{
                    **search_args, "top_k": min(top_k * 3, 100),
                })
                semantic = semantic_searcher.hybrid_search(**{
                    **search_args, "top_k": min(top_k * 3, 100),
                })
                from retrieval.ranking import reciprocal_rank_fusion
                results = reciprocal_rank_fusion([lexical, semantic], top_k)
                warnings.append(
                    "多语言向量检索为 Beta：结果使用词法与 MiniLM 向量排名融合，"
                    "尚未经过专利专家查全率验证。"
                )
            except Exception as exc:
                results = lexical_searcher.hybrid_search(**search_args)
                mode_used = "lexical"
                reason = (str(exc) if isinstance(exc, ResourceLimitError) else
                          f"{type(exc).__name__}。请确认标准依赖已安装且首次模型下载可访问后重试。")
                warnings.append(f"多语言向量检索 Beta 不可用，已明确回退到词法检索：{reason}")
        else:
            results = lexical_searcher.hybrid_search(**search_args)
        query_time = round((time.perf_counter() - started) * 1000, 1)

        patents = [
            {
                "patent_number": r.patent_number,
                "title": r.title[:100],
                "abstract": r.abstract[:200],
                "applicants": ", ".join(r.applicants[:3]),
                "year": r.year,
                "relevance_score": r.relevance_score,
            }
            for r in results
        ]

        returned_count = len(patents)
        result = PatentSearchResult(
            result_type="patent_search",
            patents=patents,
            total_hits=None,
            total_hits_exact=False,
            returned_count=returned_count,
            query_embedding_time_ms=query_time,
            warnings=warnings,
            result_metadata={
                "original_query": original_query, "expanded_query": query,
                "expansion_terms": expansion_terms, "synonym_dictionary_version": "zh-en-v1" if synonym_expansion else None,
                "cpc_filter": cpc_filter or [],
                "retrieval_mode_requested": retrieval_mode,
                "retrieval_mode_used": mode_used,
                "beta_fallback": retrieval_mode != mode_used,
                "embedding_model": (
                    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
                    if mode_used == "multilingual_hybrid_beta" else ""
                ),
                "index": (
                    getattr(semantic_searcher, "index_metadata", {})
                    if mode_used == "multilingual_hybrid_beta" else {}
                ),
            },
            algorithm_execution=AlgorithmExecution(
                algorithm_id=(
                    "multilingual_minilm_rrf_beta"
                    if mode_used == "multilingual_hybrid_beta"
                    else "tfidf_cosine_retrieval"
                ),
                algorithm_version=(
                    "1.0-beta" if mode_used == "multilingual_hybrid_beta" else "2.2"
                ),
                mode_requested=retrieval_mode,
                mode_used=mode_used,
                fallback_reason=(
                    warnings[-1] if retrieval_mode != mode_used and warnings else None
                ),
                parameters={"top_k": top_k},
            ),
        )

        return result


class ReadPatentDetailsTool(Tool):
    name = "read_patent_details"
    description = (
        "读取指定专利在当前数据源中可用的结构化记录与 Derwent 摘要。"
        "仅当数据源实际提供时才展示权利要求、说明书或法律状态。"
        "仅在检索后需要深入了解某几篇专利时使用，单次最多查询 5 篇。"
    )
    requires_confirmation = True
    parameters = {
        "patent_numbers": {
            "type": "array",
            "items": {"type": "string"},
            "description": "要获取详情的专利号列表，最多 5 个",
            "maxItems": 5,
            "required": True,
        },
    }
    required_fields = ("patent_number",)
    optional_fields = ("claims_json", "description", "legal_status")
    methodology = "按公开号精确读取当前数据源已有字段；缺失全文和法律状态时不会推断。"

    async def execute(self, storage: PatentDataStore,
                      patent_numbers: list[str] = None) -> PatentDetailsResult:
        """从 DataFrame 按 patent_number 批量查询，返回 list[FullPatent]。

        Phase 4 使用 DataFrame 过渡，Phase 5+ 迁移到 SQLite PatentRepository。
        """
        from models.patent import FullPatent
        patent_numbers = (patent_numbers or [])[:5]
        if not patent_numbers:
            return PatentDetailsResult(patents=[], warnings=["未提供专利号。"])
        if hasattr(storage, "lookup_numbers"):
            matched = storage.lookup_numbers(patent_numbers)
        else:
            df = storage.get_all()
            matched = df[df["patent_number"].isin(patent_numbers)] if "patent_number" in df else df
        if 'patent_number' not in matched.columns:
            return PatentDetailsResult(patents=[], warnings=["数据集中没有公开号字段。"])

        results = []
        for _, row in matched.iterrows():
            if isinstance(row.get("canonical_record_json"), str) and row["canonical_record_json"]:
                results.append(FullPatent.model_validate_json(row["canonical_record_json"]))
                continue
            claims = []
            raw_claims = row.get("claims_json", "")
            if isinstance(raw_claims, str) and raw_claims.lstrip().startswith("["):
                try:
                    from models.patent import Claim
                    claims = [Claim.model_validate(item) for item in json.loads(raw_claims)]
                except (ValueError, TypeError):
                    claims = []
            fp = FullPatent(
                patent_number=str(row.get("patent_number", "")),
                normalized_patent_number=str(row.get("normalized_patent_number", "")),
                application_number=str(row.get("application_number", "")),
                source_record_id=str(row.get("source_record_id", "")),
                publication_numbers=_split_str(row.get("publication_numbers", "")),
                title=str(row.get("title", "")),
                abstract=str(row.get("abstract", "")),
                applicants=_split_str(row.get("applicants", "")),
                inventors=_split_str(row.get("inventors", "")),
                ipc_codes=_split_str(row.get("ipc", "")),
                cpc_codes=_split_str(row.get("cpc_codes", "")),
                publication_date=str(row.get("publication_date", row.get("date", ""))),
                priority_date=str(row.get("priority_date", "")),
                priority_numbers=_split_str(row.get("priority_numbers", "")),
                claims=claims,
                description=str(row.get("description", "") or ""),
                forward_citations=_split_str(row.get("forward_citations", "")),
                backward_citations=_split_str(
                    row.get("backward_citations", row.get("cited_refs", ""))
                ),
                non_patent_references=_split_lines(row.get("non_patent_references", "")),
                family_members=_split_str(row.get("family_members", "")),
                family_details=_split_str(row.get("family_details", "")),
                legal_status=str(row.get("legal_status", "") or ""),
                legal_status_as_of=str(row.get("legal_status_as_of", "") or ""),
                jurisdiction=str(row.get("jurisdiction", "") or ""),
                kind_code=str(row.get("kind_code", "") or ""),
                data_as_of=str(row.get("data_as_of", "") or ""),
                source_file="",
                imported_at="",
            )
            results.append(fp)
        payload = [item.model_dump() for item in results]
        warnings = []
        if not storage.has_field("claims_json"):
            warnings.append("当前数据源不含权利要求全文。")
        if not storage.has_field("legal_status"):
            warnings.append("当前数据源不含法律状态。")
        return PatentDetailsResult(patents=payload, warnings=warnings)


def _split_str(val) -> list[str]:
    if not val or not isinstance(val, str):
        return []
    return [s.strip() for s in val.split(';') if s.strip()]


def _split_lines(val) -> list[str]:
    if not val or not isinstance(val, str):
        return []
    return [s.strip() for s in val.splitlines() if s.strip()]


# ── 全局 searcher 缓存 ──
_searcher_cache: WeakKeyDictionary = WeakKeyDictionary()
_index_lock = Lock()
_index_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lexical-index")
_index_slots = BoundedSemaphore(2)
_BACKGROUND_THRESHOLD = 100_000
_WAIT_SECONDS = 85


class _PendingIndex:
    def __init__(self):
        self.future = Future()
        self.progress = 0

    def advance(self, percent):
        self.progress = percent


def _get_searcher(storage: PatentDataStore, mode: str = "lexical", *, cpc=None, wait_ready=False):
    """Share construction within one exact store/view. Never pin a disposable view."""
    root_ref = getattr(storage, "_index_root", None)
    root = root_ref() if mode == "lexical" and root_ref is not None else None
    # Fingerprints describe content, but shard positions also depend on row order.
    rows = None
    if root is not None:
        rows = hashlib.sha256(storage._df.index.to_numpy(dtype="int64").tobytes()).digest()
    key = mode, cpc, rows
    with _index_lock:
        cached = _searcher_cache.setdefault(root if root is not None else storage, OrderedDict())
        pending = cached.get(key)
        owner = pending is None
        if owner:
            if len(cached) >= 3:
                victim = next((k for k, job in cached.items() if job.future.done()), None)
                if victim is None:
                    raise ResourceLimitError("正在构建多个检索索引，请稍后重试")
                del cached[victim]
            pending = cached[key] = _PendingIndex()
        cached.move_to_end(key)

    def failed(exc):
        with _index_lock:
            cached.pop(key, None)
        pending.future.set_exception(exc)

    def build():
        try:
            result = _build_searcher(storage, mode, cpc, pending.advance)
        except BaseException as exc:
            failed(exc)
        else:
            pending.future.set_result(result)

    if owner:
        if (getattr(storage, "disk_backed", False) and mode == "lexical"
                and storage.record_count > _BACKGROUND_THRESHOLD):
            if not _index_slots.acquire(blocking=False):
                failed(ResourceLimitError("词法索引构建队列已满，请稍后重试"))
            else:
                try:
                    _index_worker.submit(build).add_done_callback(lambda _: _index_slots.release())
                except BaseException as exc:
                    _index_slots.release()
                    failed(exc)
        else:
            build()
    deadline = time.monotonic() + _WAIT_SECONDS
    while not pending.future.done():
        checkpoint()
        if not wait_ready and time.monotonic() >= deadline:
            raise ResourceLimitError(f"后台词法索引构建进度 {pending.progress}%，请在完成后重试")
        wait([pending.future], timeout=.25)
    searcher = pending.future.result()
    if root is not None:
        # Share the immutable model and shard files, never the old view's weak proxy.
        searcher = copy(searcher)
        searcher.store = proxy(storage)
    return searcher


def prepare_lexical_index(store):
    """Warm an index explicitly outside the timed query path."""
    return _get_searcher(store, wait_ready=True)


def _build_searcher(storage, mode, cpc, progress):
    from retrieval.search import PatentSearcher
    from retrieval.sharded import INDEX_COLUMNS, ShardedLexicalSearcher, index_batches
    from retrieval.vector_store import create_vector_store

    disk = getattr(storage, "disk_backed", False)
    if disk and mode == "lexical":
        return ShardedLexicalSearcher(storage, _row_to_pseudo_patent, cpc=cpc, progress=progress)
    if mode != "lexical":
        # The optional local model uses dense 384-dimensional vectors, plus
        # normalized copies, input documents and metadata. Budget separately.
        count = storage.record_count if hasattr(storage, "record_count") else len(storage.get_all())
        estimate = 512 * 1024**2 + count * (384 * 4 * 3 + 4096)
        if estimate > SearchTool.memory_budget_mb * 1024**2:
            raise ResourceLimitError("多语言模型和稠密索引预计超过内存预算。")
    backend = "tfidf" if mode == "lexical" else "sentence_transformers"
    vector_store = create_vector_store(
        persist_dir="./data/chroma_db",
        embedding_backend=backend,
        prefer_chromadb=False,  # exact lexical ranking; no persistent ANN state
    )
    searcher = PatentSearcher(
        vector_store=vector_store,
        patent_store=proxy(storage),
    )

    # Build or restore the explicit Beta index. The local model itself is
    # downloaded by sentence-transformers on first use.
    restored = False
    index_dir = None
    if mode == "multilingual_vector_beta":
        from patent_agent.application import SearchIndexService
        from retrieval.embedding import MULTILINGUAL_BETA_MODEL
        cache = SearchIndexService()
        fingerprint = storage.dataset_fingerprint()
        if cpc is not None:
            fingerprint += json.dumps(cpc, ensure_ascii=False)
        index_dir = cache.directory(fingerprint, MULTILINGUAL_BETA_MODEL)
        restored = vector_store.load_index(index_dir)
    if restored:
        searcher.index_metadata = {
            "cache_hit": True,
            "record_count": vector_store.count(),
            "index_version": "multilingual-rrf-v1",
            "cache_key": index_dir.name,
        }
    else:
        def patents():
            frames = (frame for _, frame in index_batches(storage, INDEX_COLUMNS, cpc)) if (
                hasattr(storage, "iter_batches")
            ) else [storage.get_all()]
            for frame in frames:
                if "title" not in frame:
                    continue
                for values in frame.itertuples(index=False, name=None):
                    yield _row_to_pseudo_patent(dict(zip(frame.columns, values)))

        searcher.build_from_patents(patents())
        if index_dir is not None:
            size = vector_store.save_index(index_dir)
            searcher.index_metadata = {
                "cache_hit": False,
                "record_count": vector_store.count(),
                "index_size_bytes": size,
                "index_version": "multilingual-rrf-v1",
                "cache_key": index_dir.name,
            }

    return searcher


def _row_to_pseudo_patent(row) -> "FullPatent":
    """DataFrame row → FullPatent-like object for embedding.

    Explicitly converts all fields to plain Python types to avoid
    numpy array truth-value errors from Parquet deserialization.
    """
    from types import SimpleNamespace
    return SimpleNamespace(
        patent_number=str(row.get("patent_number", "")),
        title=str(row.get("title", "")),
        abstract=str(row.get("abstract", "")),
        claims=[],
        publication_date=str(row.get("publication_date", row.get("date", ""))),
        applicants=list(_safe_list(
            row.get("applicant_canonical_names", row.get("applicants", ""))
        )),
        ipc_codes=list(_safe_list(row.get("ipc", ""))),
        backward_citations=list(_safe_list(
            row.get("backward_citations", row.get("cited_refs", ""))
        )),
        family_members=list(_safe_list(row.get("family_members", ""))),
        publication_numbers=list(_safe_list(row.get("publication_numbers", ""))),
        priority_numbers=list(_safe_list(row.get("priority_numbers", ""))),
        forward_citations=list(_safe_list(row.get("forward_citations", ""))),
    )


def _safe_list(val) -> list[str]:
    if val is None:
        return []
    if isinstance(val, str):
        return [c.strip() for c in val.split(';') if c.strip()]
    # numpy array or Python list from parquet
    if hasattr(val, 'tolist'):
        return [str(x).strip() for x in val.tolist() if str(x).strip()]
    if isinstance(val, (list, tuple)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


# 注册
tool_registry.register(SearchTool())
tool_registry.register(ReadPatentDetailsTool())
