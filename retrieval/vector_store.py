"""ChromaDB 向量存储管理

metadata 字段: patent_number, is_deleted=False, year, ipc_codes, applicants, title, abstract
search() 默认 where={"is_deleted": False} 保证 Top-K 语义不被软删除截断
"""

import os
from heapq import nsmallest
import logging
import json
from pathlib import Path
from typing import Optional

import numpy as np

from models.patent import FullPatent, PatentSummary
from retrieval.embedding import build_embedding_text, create_embedding_provider

logger = logging.getLogger(__name__)


def _string_list(value) -> list[str]:
    """Normalize model/list metadata without numpy truth-value ambiguity."""
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(";") if item.strip()]
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _metadata_matches(metadata: dict, filters: dict | None) -> bool:
    """Evaluate the small metadata-filter subset shared by both backends."""
    if not filters:
        return True
    for field, condition in filters.items():
        value = metadata.get(field)
        if not isinstance(condition, dict):
            if value != condition:
                return False
            continue
        for operator, expected in condition.items():
            if operator == "$in":
                if value not in expected:
                    return False
            elif operator == "$gte":
                if value is None or value < expected:
                    return False
            elif operator == "$lte":
                if value is None or value > expected:
                    return False
            elif operator == "$eq":
                if value != expected:
                    return False
            else:
                raise ValueError(f"Unsupported vector metadata operator: {operator}")
    return True


def _compile_filters(filters):
    """Prepare membership once, leaving the caller's Chroma filters untouched."""
    if not filters:
        return None
    return {
        key: {**condition, "$in": frozenset(condition["$in"])}
        if isinstance(condition, dict) and "$in" in condition else condition
        for key, condition in filters.items()
    }


def summary_from_metadata(number, meta, score):
    ipc_codes = _string_list(meta.get("ipc_codes", ""))
    ipc_sec = meta.get("ipc_section", "")
    return PatentSummary(
        patent_number=number,
        title=meta.get("title", "")[:200],
        abstract=meta.get("abstract", "")[:500],
        applicants=_string_list(meta.get("applicants", ""))[:5],
        year=meta.get("year"),
        ipc_sections=ipc_codes or ([ipc_sec] if ipc_sec else []),
        relevance_score=round(float(score), 4),
    )


def _chroma_where(filters: dict | None) -> dict:
    """Translate the shared flat filter contract into valid Chroma syntax."""
    clauses: list[dict] = [{"is_deleted": {"$eq": False}}]
    for field, condition in (filters or {}).items():
        if isinstance(condition, dict):
            clauses.extend({field: {operator: expected}}
                           for operator, expected in condition.items())
        else:
            clauses.append({field: {"$eq": condition}})
    return clauses[0] if len(clauses) == 1 else {"$and": clauses}

# ChromaDB 是可选的
try:
    import chromadb
    from chromadb.config import Settings
    HAS_CHROMADB = True
except ImportError:
    HAS_CHROMADB = False
    chromadb = None


class PatentVectorStore:
    """ChromaDB 专利向量索引。

    嵌入文本: title + abstract + first_independent_claim
    metadata: {patent_number, is_deleted, year, ipc_section, title, abstract}
    """

    COLLECTION_NAME = "patents"
    _instance = None

    def __init__(self, persist_dir: str = "./data/chroma_db",
                 embedding_backend: str = "auto"):
        if not HAS_CHROMADB:
            raise ImportError(
                "chromadb not installed. Run: pip install chromadb"
            )
        self.persist_dir = persist_dir
        os.makedirs(persist_dir, exist_ok=True)

        self._client = chromadb.PersistentClient(
            path=persist_dir,
            settings=Settings(anonymized_telemetry=False),
        )
        self._embedder = create_embedding_provider(backend=embedding_backend)

        # 获取或创建 collection
        try:
            self._collection = self._client.get_collection(
                self.COLLECTION_NAME,
            )
        except Exception:
            self._collection = self._client.create_collection(
                self.COLLECTION_NAME,
                metadata={"hnsw:space": "cosine"},
            )
        self._id_counter = 0

    # ── 索引构建 ──
    def build_index(self, patents: list[FullPatent]) -> int:
        """全量构建索引。先清空 collection，再批量插入。

        Returns: 索引的专利数量
        """
        if not patents:
            return 0

        # 删除旧 collection 并重建
        try:
            self._client.delete_collection(self.COLLECTION_NAME)
        except Exception:
            pass
        self._collection = self._client.create_collection(
            self.COLLECTION_NAME,
            metadata={"hnsw:space": "cosine"},
        )

        # 分批处理
        batch_size = 1000
        total = 0
        for i in range(0, len(patents), batch_size):
            batch = patents[i:i + batch_size]
            total += self.add_patents(batch)
        return total

    def add_patents(self, patents: list[FullPatent]) -> int:
        """批量添加专利到索引"""
        if not patents:
            return 0

        ids = []
        texts = []
        metadatas = []
        for p in patents:
            pid = p.patent_number
            ids.append(pid)
            texts.append(build_embedding_text(p))
            metadatas.append(self._build_metadata(p))

        # 生成 embeddings
        vectors = self._embedder.embed(texts)

        # 添加
        from scipy.sparse import issparse
        self._collection.add(
            ids=ids,
            embeddings=(vectors.toarray().tolist() if issparse(vectors) else vectors.tolist()),
            metadatas=metadatas,
            documents=texts,
        )
        return len(patents)

    def _build_metadata(self, patent: FullPatent) -> dict:
        ipc_codes = _string_list(getattr(patent, "ipc_codes", []))
        applicants = _string_list(getattr(patent, "applicants", []))
        ipc_section = ""
        if ipc_codes:
            first = ipc_codes[0]
            ipc_section = first[0] if first and first[0].isalpha() else ""
        year = 0
        if patent.publication_date and len(patent.publication_date) >= 4:
            try:
                year = int(patent.publication_date[:4])
            except ValueError:
                pass
        return {
            "patent_number": patent.patent_number,
            "is_deleted": False,
            "year": year,
            "ipc_section": ipc_section,
            "ipc_codes": ";".join(ipc_codes),
            "applicants": ";".join(applicants),
            "title": patent.title[:200],
            "abstract": patent.abstract[:200],
        }

    # ── 检索 ──
    def search(self, query: str, top_k: int = 20,
               filters: dict = None) -> list[PatentSummary]:
        """语义搜索。

        Args:
            query: 自然语言查询
            top_k: 返回数量
            filters: ChromaDB where 条件（如 {"year": {"$gte": 2020}}）

        Returns:
            PatentSummary 列表（轻量，不含 claims/description/citations）
        """
        where = _chroma_where(filters)

        query_vec = self._embedder.embed([query])[0]
        from scipy.sparse import issparse
        query_values = query_vec.toarray().ravel().tolist() if issparse(query_vec) else query_vec.tolist()

        results = self._collection.query(
            query_embeddings=[query_values],
            n_results=top_k,
            where=where,
            include=["metadatas", "documents", "distances"],
        )

        return self._to_patent_summaries(results)

    def search_similar(self, patent_id: str,
                       top_k: int = 10) -> list[PatentSummary]:
        """查询与指定专利相似的专利"""
        # 先获取目标专利的 embedding
        existing = self._collection.get(
            ids=[patent_id],
            include=["embeddings"],
        )
        if not existing["embeddings"]:
            return []

        query_vec = existing["embeddings"][0]
        results = self._collection.query(
            query_embeddings=[query_vec],
            n_results=top_k + 1,  # +1 因为第一个可能是自己
            where={"is_deleted": False},
            include=["metadatas", "documents", "distances"],
        )

        summaries = self._to_patent_summaries(results)
        # 排除自身
        return [s for s in summaries if s.patent_number != patent_id][:top_k]

    def _to_patent_summaries(self,
                             chroma_results: dict) -> list[PatentSummary]:
        """ChromaDB 结果 → PatentSummary 列表"""
        ids_list = chroma_results.get("ids", [[]])[0]
        metas_list = chroma_results.get("metadatas", [[]])[0]
        distances = chroma_results.get("distances", [[]])[0]

        summaries = []
        for i, pid in enumerate(ids_list):
            meta = metas_list[i] if i < len(metas_list) else {}
            dist = distances[i] if i < len(distances) else 0.0
            # cosine distance → similarity score (0-1)
            score = max(0.0, 1.0 - dist) if dist else 1.0

            ipc_codes = _string_list(meta.get("ipc_codes", ""))
            ipc_sec = meta.get("ipc_section", "")
            summaries.append(PatentSummary(
                patent_number=pid,
                title=meta.get("title", "")[:200],
                abstract=meta.get("abstract", "")[:500],
                applicants=_string_list(meta.get("applicants", ""))[:5],
                year=meta.get("year"),
                ipc_sections=ipc_codes or ([ipc_sec] if ipc_sec else []),
                relevance_score=round(score, 4),
            ))
        return summaries

    # ── 删除 ──
    def mark_deleted(self, patent_numbers: list[str]):
        """软删除: 更新 metadata.is_deleted=True"""
        for pid in patent_numbers:
            try:
                self._collection.update(
                    ids=[pid],
                    metadatas=[{"is_deleted": True}],
                )
            except Exception:
                logger.warning(f"Failed to mark_deleted: {pid}")

    def delete_by_ids(self, patent_ids: list[str]):
        """物理删除 ChromaDB 记录"""
        if patent_ids:
            self._collection.delete(ids=patent_ids)

    def rebuild_index(self, patents: list[FullPatent]):
        """全量重建索引"""
        self.build_index(patents)

    # ── 元数据 ──
    def count(self) -> int:
        """索引中的记录数"""
        try:
            return self._collection.count()
        except Exception:
            return 0


# ── 简易内存向量存储（无需 ChromaDB 的降级方案） ──
class InMemoryVectorStore:
    """内存向量存储 — 用于 ChromaDB 不可用时的降级方案"""

    def __init__(self, embedder=None):
        self._embedder = embedder or create_embedding_provider(backend="tfidf")
        self._ids: list[str] = []
        self._vectors: np.ndarray = None
        self._metadatas: list[dict] = []
        self._documents: list[str] = []

    def build_index(self, patents: list[FullPatent]) -> int:
        self._ids = []
        self._metadatas = []
        self._documents = []
        self._vectors = None
        if not patents:
            return 0
        for p in patents:
            self._ids.append(p.patent_number)
            self._metadatas.append(self._build_metadata(p))
            self._documents.append(build_embedding_text(p))
        if self._documents:
            self._vectors = self._embedder.embed(self._documents)
        return len(self._ids)

    @staticmethod
    def _build_metadata(patent: FullPatent) -> dict:
        ipc_codes = _string_list(getattr(patent, "ipc_codes", []))
        applicants = _string_list(getattr(patent, "applicants", []))
        ipc_section = ""
        if ipc_codes:
            first = ipc_codes[0]
            ipc_section = first[0] if first and first[0].isalpha() else ""
        year = 0
        if patent.publication_date and len(patent.publication_date) >= 4:
            try:
                year = int(patent.publication_date[:4])
            except ValueError:
                pass
        return {
            "patent_number": patent.patent_number,
            "is_deleted": False,
            "year": year,
            "ipc_section": ipc_section,
            "ipc_codes": ";".join(ipc_codes),
            "applicants": ";".join(applicants),
            "title": patent.title[:200],
            "abstract": patent.abstract[:200],
        }

    def search(self, query, top_k=20, filters=None) -> list[PatentSummary]:
        if self._vectors is None or len(self._ids) == 0:
            return []
        q_vec = self._embedder.embed([query])[0]
        # cosine similarity
        from scipy.sparse import issparse
        if issparse(self._vectors):
            # TF-IDF rows are already L2 normalized.
            product = self._vectors @ q_vec.T
            scores = product.toarray().ravel()
        else:
            norms_d = np.linalg.norm(self._vectors, axis=1)
            norm_q = np.linalg.norm(q_vec)
            denom = norms_d * norm_q
            denom[denom == 0] = 1.0
            scores = np.dot(self._vectors, q_vec) / denom

        # Apply structured scope before sorting/truncating Top-K.
        compiled = _compile_filters(filters)
        best = nsmallest(top_k, (
            (-float(scores[i]), self._ids[i], i)
            for i, m in enumerate(self._metadatas)
            if not m.get("is_deleted", False) and _metadata_matches(m, compiled)
        ))

        return [summary_from_metadata(number, self._metadatas[i], -score)
                for score, number, i in best]

    def search_similar(self, patent_id, top_k=10) -> list[PatentSummary]:
        if patent_id not in self._ids:
            return []
        idx = self._ids.index(patent_id)
        q_vec = self._vectors[idx]
        from scipy.sparse import issparse
        if issparse(self._vectors):
            scores = (self._vectors @ q_vec.T).toarray().ravel()
        else:
            scores = np.dot(self._vectors, q_vec) / (
                np.linalg.norm(self._vectors, axis=1) * np.linalg.norm(q_vec) + 1e-8
            )
        best = nsmallest(top_k, (
            (-float(scores[i]), self._ids[i], i) for i in range(len(self._ids))
            if i != idx and not self._metadatas[i].get("is_deleted", False)
        ))

        return [summary_from_metadata(number, self._metadatas[i], -score)
                for score, number, i in best]

    def mark_deleted(self, patent_numbers: list[str]):
        selected = set(patent_numbers)
        for m in self._metadatas:
            if m["patent_number"] in selected:
                m["is_deleted"] = True

    def add_patents(self, patents: list[FullPatent]) -> int:
        if not patents:
            return 0
        new_texts = [build_embedding_text(p) for p in patents]
        new_vecs = self._embedder.embed(new_texts)
        for i, p in enumerate(patents):
            self._ids.append(p.patent_number)
            self._documents.append(new_texts[i])
            self._metadatas.append(self._build_metadata(p))
        if self._vectors is None:
            self._vectors = new_vecs
        else:
            from scipy.sparse import issparse, vstack
            self._vectors = (
                vstack([self._vectors, new_vecs], format="csr")
                if issparse(self._vectors) or issparse(new_vecs)
                else np.vstack([self._vectors, new_vecs])
            )
        return len(patents)

    def count(self) -> int:
        return len(self._ids)

    def save_index(self, directory: str | Path) -> int:
        """Persist vectors without serializing executable Python objects."""
        if self._vectors is None:
            return 0
        root = Path(directory)
        root.mkdir(parents=True, exist_ok=True)
        from scipy.sparse import issparse, save_npz
        vectors_tmp = root / "vectors.tmp.npz"
        records_tmp = root / "records.tmp.json"
        if issparse(self._vectors):
            save_npz(vectors_tmp, self._vectors, compressed=True)
            vectors_target = root / "vectors.npz"
        else:
            vectors_tmp = root / "vectors.tmp.npy"
            np.save(vectors_tmp, self._vectors, allow_pickle=False)
            vectors_target = root / "vectors.npy"
        records_tmp.write_text(json.dumps({
            "ids": self._ids,
            "metadatas": self._metadatas,
            "documents": self._documents,
        }, ensure_ascii=False), encoding="utf-8")
        vectors_tmp.replace(vectors_target)
        records_tmp.replace(root / "records.json")
        return int(vectors_target.stat().st_size + (root / "records.json").stat().st_size)

    def load_index(self, directory: str | Path) -> bool:
        root = Path(directory)
        vectors_path = root / "vectors.npy"
        sparse_vectors_path = root / "vectors.npz"
        records_path = root / "records.json"
        if not (vectors_path.is_file() or sparse_vectors_path.is_file()) or not records_path.is_file():
            return False
        payload = json.loads(records_path.read_text(encoding="utf-8"))
        if sparse_vectors_path.is_file():
            from scipy.sparse import load_npz
            vectors = load_npz(sparse_vectors_path).tocsr()
        else:
            vectors = np.load(vectors_path, allow_pickle=False)
        ids = [str(item) for item in payload.get("ids", [])]
        metadatas = list(payload.get("metadatas", []))
        documents = [str(item) for item in payload.get("documents", [])]
        if len(ids) != len(metadatas) or len(ids) != len(documents) or len(ids) != vectors.shape[0]:
            return False
        self._ids, self._metadatas, self._documents, self._vectors = (
            ids, metadatas, documents, vectors,
        )
        return True


def create_vector_store(persist_dir: str = "./data/chroma_db",
                        embedding_backend: str = "auto",
                        prefer_chromadb: bool = True):
    """工厂函数: 优先 ChromaDB，降级内存存储"""
    if prefer_chromadb and HAS_CHROMADB:
        try:
            return PatentVectorStore(
                persist_dir=persist_dir,
                embedding_backend=embedding_backend,
            )
        except Exception:
            pass
    logger.info("使用 InMemoryVectorStore（无需 ChromaDB）")
    embedder = create_embedding_provider(backend=embedding_backend)
    return InMemoryVectorStore(embedder=embedder)
