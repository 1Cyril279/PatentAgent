"""Exact lexical ranking over a sealed store, with one global vocabulary."""

from collections import Counter
from contextlib import closing
from heapq import nsmallest
from pathlib import Path
import sqlite3
import tempfile
from weakref import proxy

import numpy as np
from scipy.sparse import load_npz, save_npz

from retrieval.embedding import TFIDFEmbedding
from retrieval.vector_store import InMemoryVectorStore, summary_from_metadata
from tools.runtime import ResourceLimitError, checkpoint


INDEX_COLUMNS = ["patent_number", "title", "abstract", "publication_date", "date",
                 "applicant_canonical_names", "applicants", "ipc"]
_VOCABULARY_BUFFER = 150_000


def cpc_mask(frame, prefixes):
    if "cpc_codes" not in frame or not prefixes:
        return np.zeros(len(frame), dtype=bool)
    return frame["cpc_codes"].fillna("").astype(str).map(
        lambda value: any(code.strip().upper().startswith(prefixes)
                          for code in value.split(";") if code.strip())
    ).to_numpy(dtype=bool)


def index_batches(store, columns, cpc=None, batch_size=8192):
    """Return source positions even when the selected rows are not contiguous."""
    offset = 0
    wanted = columns if cpc is None else [*columns, "cpc_codes"]
    for frame in store.iter_batches(wanted, batch_size=batch_size):
        checkpoint()
        positions = np.arange(offset, offset + len(frame), dtype=np.int64)
        offset += len(frame)
        if cpc is not None:
            selected = cpc_mask(frame, cpc)
            positions, frame = positions[selected], frame.loc[selected]
        if not frame.empty:
            yield positions, frame


def _documents(frame):
    # Same input as build_embedding_text for search, which does not index claims.
    abstracts = frame["abstract"] if "abstract" in frame else [""] * len(frame)
    for title, abstract in zip(frame["title"], abstracts):
        yield f"{title}\n{abstract}" if str(abstract) else str(title)


def _fit_model(batches, directory, advance):
    """Collect global TF and DF, spilling distinct tokens to a disposable database.

    sklearn selects the most frequent terms *after* lexicographical reindexing.
    At the cutoff its NumPy argsort tie handling matters. The CSR traversal for
    fitted documents, however, follows first occurrence; keep that order so
    float32 dot products use the same accumulation order as fit_transform.
    """
    vectorizer = TFIDFEmbedding().vectorizer
    analyze = vectorizer.build_analyzer()
    counts = {}
    total = 0
    db_path = directory / "terms.db"
    with closing(sqlite3.connect(db_path)) as db:
        db.execute("CREATE TABLE terms(term TEXT UNIQUE, tf INTEGER, df INTEGER)")

        def flush():
            db.executemany(
                "INSERT INTO terms VALUES (?, ?, ?) ON CONFLICT(term) DO UPDATE "
                "SET tf=tf+excluded.tf, df=df+excluded.df",
                ((term, tf, df) for term, (tf, df) in counts.items()),
            )
            counts.clear()

        for positions, frame in batches():
            for doc in _documents(frame):
                for term, frequency in Counter(analyze(doc)).items():
                    value = counts.get(term)
                    if value is None:
                        counts[term] = [frequency, 1]
                    else:
                        value[0] += frequency
                        value[1] += 1
                if len(counts) >= _VOCABULARY_BUFFER:
                    flush()
            total += len(frame)
            advance(int(positions[-1]) + 1)
        if total == 0:
            return None
        flush()
        size = db.execute("SELECT COUNT(*) FROM terms").fetchone()[0]
        if not size:
            raise ValueError("empty vocabulary; perhaps the documents only contain stop words")
        if size > 16_000_000:  # cap in-memory TF and sort arrays at ~256 MiB
            raise ResourceLimitError("词法索引的不同词项过多，请缩小分析范围")
        frequencies = np.fromiter(
            (row[0] for row in db.execute("SELECT tf FROM terms ORDER BY term")),
            dtype=np.float64, count=size,
        )
        frequencies *= -1
        selected = set(frequencies.argsort()[:vectorizer.max_features].tolist())
        retained = sorted(
            row for index, row in enumerate(db.execute("SELECT rowid, term, df FROM terms ORDER BY term"))
            if index in selected
        )
    db_path.unlink()
    vectorizer.set_params(vocabulary={term: i for i, (_, term, _) in enumerate(retained)})
    df = np.asarray([count for _, _, count in retained], dtype=np.float64)
    vectorizer.idf_ = np.log((total + 1.0) / (df + 1.0)) + 1.0
    return vectorizer


class ShardedLexicalSearcher:
    """Keep only IDs and row positions resident. Open one sparse shard per scan."""

    def __init__(self, store, patent_factory, cpc=None, batch_size=8192, progress=None):
        self.store = proxy(store)
        self.cpc = cpc
        self._patent = patent_factory
        self._temp = tempfile.TemporaryDirectory(prefix="patentagent-lexical-")
        root = Path(self._temp.name)
        self.shards = []
        count = max(1, store.record_count)

        def batches():
            return index_batches(store, ["patent_number", "title", "abstract"], cpc, batch_size)

        def report(done):
            if progress:
                progress(int(100 * done / (2 * count)))

        try:
            self.model = _fit_model(batches, root, report)
            if self.model is None:
                return
            for positions, frame in batches():
                vectors = self.model.transform(_documents(frame)).astype(np.float32).tocsr()
                path = root / f"{len(self.shards)}.npz"
                save_npz(path, vectors, compressed=False)
                self.shards.append((path, frame["patent_number"].astype(str).tolist(), positions))
                report(count + int(positions[-1]) + 1)
        except (OSError, sqlite3.Error) as exc:
            self._temp.cleanup()
            raise ResourceLimitError("无法写入临时词法索引，请检查磁盘空间和访问权限") from exc
        except BaseException:
            self._temp.cleanup()
            raise

    def hybrid_search(self, query, top_k=20, year_range=None, ipc_filter=None, applicant_filter=None):
        if self.model is None:
            return []
        allowed = None
        if year_range or ipc_filter or applicant_filter:
            columns = ["patent_number"] + (["cpc_codes"] if self.cpc is not None else [])
            frame = self.store.query(
                year_start=year_range[0] if year_range else None,
                year_end=year_range[1] if year_range else None,
                ipc_filter=ipc_filter, applicant_filter=applicant_filter, columns=columns,
            )
            if self.cpc is not None:
                frame = frame.loc[cpc_mask(frame, self.cpc)]
            allowed = {str(v) for v in frame["patent_number"].dropna() if str(v).strip()}
            if not allowed:
                return []
        vector = self.model.transform([query]).astype(np.float32).T

        def candidates():
            for path, numbers, positions in self.shards:
                checkpoint()
                scores = (load_npz(path) @ vector).toarray().ravel()
                yield from nsmallest(top_k, (
                    (-float(scores[i]), number, int(positions[i]))
                    for i, number in enumerate(numbers) if allowed is None or number in allowed
                ))

        best = nsmallest(top_k, candidates())
        if not best:
            return []
        hits = self.store.take_rows([position for _, _, position in best], columns=INDEX_COLUMNS)
        return [
            summary_from_metadata(number, InMemoryVectorStore._build_metadata(self._patent(row)), -score)
            for (score, number, _), row in zip(best, hits.to_dict("records"), strict=True)
        ]
