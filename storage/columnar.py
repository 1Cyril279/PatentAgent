"""Immutable, rebuildable row groups. Physical row numbers survive scoped sorting."""
from copy import copy, deepcopy
from functools import cached_property
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from weakref import ref

import numpy as np
import pandas as pd

from storage.datastore import (
    PatentDataStore, _FIELD_MAP, _FINGERPRINT_SCHEME, _VOLATILE_FINGERPRINT_FIELDS,
)

HOT = set("""patent_number application_number publication_date filing_date grant_date
priority_date priority_numbers family_id ipc country jurisdiction applicants inventors
applicant_canonical_names inventor_canonical_names applicant_entity_ids inventor_entity_ids
publication_numbers family_members backward_citations year month data_as_of""".split())
FORMAT = "parquet-v1"
DIRECTORY = ".pa-columns"


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_hashes(root):
    return {p.relative_to(root).as_posix(): checksum(p) for p in root.rglob("*")
            if p.is_file() and not any(x.startswith(".") for x in p.relative_to(root).parts)}


def logical_columns(columns):
    return sorted(c for c in columns if not c.startswith("_") and c not in _VOLATILE_FINGERPRINT_FIELDS)


class ParquetStore(PatentDataStore):
    disk_backed = True

    @classmethod
    def build(cls, source_dir, frames, adapter, report, *, compression="snappy", check=lambda: None):
        root = Path(source_dir).resolve()
        destination = root / DIRECTORY
        work = Path(tempfile.mkdtemp(dir=root, prefix=".pa-build-"))
        try:
            parts = []
            columns = []
            memory = {}
            sources = source_hashes(root)
            for batch in frames:
                check()
                if batch.empty:
                    continue
                frame = PatentDataStore(batch)._df
                if columns and list(frame) != columns:
                    raise ValueError("分区字段不一致")
                columns = list(frame)
                usage = frame.memory_usage(index=False, deep=True)
                size = int(usage.sum())
                if shutil.disk_usage(work).free < size * 2 + 16 * 2**20:
                    raise OSError("临时磁盘空间不足，请清理后重试")
                for col in columns:
                    memory[col] = memory.get(col, 0) + int(usage[col])
                path = work / f"{len(parts):06}.parquet"
                frame.to_parquet(path, index=False, engine="pyarrow", compression=compression)
                parts.append(dict(rows=len(frame), sha256=checksum(path)))
            if sources != source_hashes(root):
                raise ValueError("导入过程中源文件被修改")
            manifest = dict(format=FORMAT, scheme=_FINGERPRINT_SCHEME, adapter=adapter,
                            columns=columns, memory=memory, parts=parts, sources=sources)
            # A nullable year in any part forces pandas' global integer -> float promotion.
            year_float = any(pd.api.types.is_float_dtype(
                pd.read_parquet(path, columns=["year"]).year) for path in work.glob("*.parquet")
            ) if "year" in columns else False
            manifest["year_float"] = year_float
            with (work / "rows.bin").open("wb") as target:
                for path in sorted(work.glob("*.parquet")):
                    check()
                    frame = pd.read_parquet(path)
                    if year_float:
                        frame["year"] = frame.year.astype(float)
                    target.writelines(cls.row_hashes(frame, logical_columns(columns)))
            manifest["hashes"] = checksum(work / "rows.bin")
            meta = work / "manifest.json"
            meta.write_text(json.dumps(manifest, sort_keys=True), encoding="utf8")
            check()
            receipt = checksum(meta)
            work.rename(destination)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        return cls.open(root, {**report, "column_manifest_sha256": receipt})

    @property
    def directory(self):
        return Path(self._source_dir) / DIRECTORY

    def _part(self, index):
        return self.directory / f"{index:06}.parquet"

    @classmethod
    def open(cls, source_dir, report):
        store = cls(source_dir=str(Path(source_dir).resolve()))
        root = store.directory
        meta = root / "manifest.json"
        if root.resolve() != root or checksum(meta) != report["column_manifest_sha256"]:
            raise ValueError("requires_reimport: 分区清单校验失败")
        info = json.loads(meta.read_text(encoding="utf8"))
        if (info["format"] != FORMAT or info["scheme"] != _FINGERPRINT_SCHEME
                or source_hashes(root.parent) != info["sources"]
                or checksum(root / "rows.bin") != info["hashes"]):
            raise ValueError("requires_reimport: 数据源或行摘要发生变化")
        store._adapter_name = info["adapter"]
        store._import_report = report
        store._info = info
        store._ends = np.cumsum([item["rows"] for item in info["parts"]])
        frames = []
        for i, part in enumerate(info["parts"]):
            path = store._part(i)
            if path.resolve() != path or checksum(path) != part["sha256"]:
                raise ValueError("requires_reimport: 分区损坏")
            frame = pd.read_parquet(path, columns=[c for c in info["columns"] if c in HOT])
            if info["year_float"]:
                frame["year"] = frame.year.astype(float)
            if len(frame) != part["rows"]:
                raise ValueError("分区行数不符")
            frames.append(frame)
        if frames:
            store._df = pd.concat(frames, ignore_index=True)
        store._hashes = np.fromfile(root / "rows.bin", dtype="V32")
        if len(store._hashes) != store.record_count:
            raise ValueError("行摘要数量不符")
        store._coverage = {}
        return store

    def _scope_view(self, selected, scope_count):
        scoped = copy(self)
        # Row positions belong to this specific open generation, including nested views.
        scoped._index_root = getattr(self, "_index_root", ref(self))
        scoped._df = selected.loc[:, [c for c in selected if c in HOT]]
        scoped._scope_record_count_before_family_dedup = scope_count
        scoped._cached_summary = None
        scoped._coverage = {}
        for key in ("_identity", "_audit", "_locations", "_claim_quality"):
            scoped.__dict__.pop(key, None)
        return scoped

    @cached_property
    def _identity(self):
        if self.is_empty and not self._import_report.get("application_evidence"):
            return "empty"
        rows = self._hashes[self._df.index.to_numpy(dtype=int)]
        return self._digest_rows(logical_columns(self._info["columns"]), map(bytes, rows), len(rows))

    def dataset_fingerprint(self):
        return self._identity

    @cached_property
    def _audit(self):
        return super().audit()

    def audit(self):
        return deepcopy(self._audit)

    def field_coverage(self, field_name):
        col = _FIELD_MAP.get(field_name, field_name)
        if col not in self._info["columns"] or not self.record_count:
            return 0.0
        if col not in self._coverage:
            count = sum(int(batch[col].map(self._has_value).sum()) for batch in self.iter_batches([col]))
            self._coverage[col] = round(count / self.record_count, 4)
        return self._coverage[col]

    def take_rows(self, positions, columns=None):
        wanted = self._info["columns"]
        cols = wanted if columns is None else [c for c in columns if c in wanted]
        selected = self._df.iloc[positions]
        missing = [c for c in cols if c not in selected]
        if not missing or selected.empty:
            return selected.reindex(columns=cols).copy()
        from tools.runtime import checkpoint
        ids = selected.index.to_numpy()
        partitions = np.searchsorted(self._ends, ids, side="right")
        chunks = []
        for part, indexes in pd.Series(partitions).groupby(partitions, sort=False).groups.items():
            checkpoint()
            raw = pd.read_parquet(self._part(part), columns=missing)
            offset = self._ends[part - 1] if part else 0
            piece = raw.iloc[ids[indexes] - offset].copy()
            piece.index = indexes
            chunks.append(piece)
        extra = pd.concat(chunks).sort_index()
        result = selected[[c for c in cols if c in selected]].copy()
        for c in missing:
            result[c] = extra[c].array
        return result[cols]

    def iter_batches(self, columns=None, batch_size=8192):
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        from tools.runtime import checkpoint
        for start in range(0, self.record_count, batch_size):
            checkpoint()
            yield self.take_rows(slice(start, start + batch_size), columns)

    def estimate_working_mb(self, name, params):
        # Whole-column projections and bounded batch readers have different peaks.
        # Citation graph nodes/edges are charged separately by check_graph_budget.
        projections = {
            "analyze_country_distribution": ("country",),
            "analyze_lifecycle": ("year", "month", "publication_date"),
            "analyze_ipc_distribution": ("year", "ipc", "family_id", "patent_number"),
            "analyze_patent_valuation": ("patent_number", "publication_numbers", "title",
                "publication_date", "date", "ipc", "cited_refs", "backward_citations",
                "family_members", "forward_citations", "source_file"),
            "analyze_tech_roadmap": ("year", "date", "publication_date", "patent_number",
                "title", "backward_citations", "cited_refs", "family_id", "family_members",
                "priority_date", "ipc"),
            "analyze_citation_network": ("patent_number", "title", "publication_date", "date",
                "applicants", "ipc", "publication_numbers", "family_members", "cited_refs",
                "backward_citations"),
            "analyze_concentration": ("patent_number", "applicants", "ipc", "family_id", "year"),
            "analyze_co_network": ("applicants", "applicant_canonical_names"),
        }
        memory = self._info["memory"]
        width = sum(memory.get(c, 0) for c in projections.get(name, memory)) / max(len(self._hashes), 1)
        # Large inputs use a bounded representation or fail before materializing a graph.
        from engine.citation import compact_graph
        batched = name == "analyze_co_network" or (
            compact_graph(self) and name in {
                "analyze_tech_roadmap", "analyze_patent_valuation", "analyze_citation_network",
            }
        )
        if batched:
            reserve = 512 if name in {"analyze_co_network", "analyze_tech_roadmap"} else 896
            return round(reserve + min(8192, self.record_count) * width * 2 / 2**20, 2)
        full = name in {"analyze_tech_roadmap", "analyze_patent_valuation", "analyze_citation_network",
                        "analyze_concentration"}
        rows = self.record_count if full else min(8192, self.record_count)
        per_row = {"analyze_patent_trend": 560, "audit_trend_robustness": 800,
                   "analyze_ipc_distribution": 720, "analyze_co_network": 4200,
                   "analyze_country_distribution": 0, "analyze_lifecycle": 0,
                   "analyze_tech_roadmap": 0, "analyze_patent_valuation": 0,
                   "analyze_citation_network": 0}
        return round((rows * width * 2 + self.record_count * per_row.get(name, 480)) / 2**20, 2)

    def get_columns(self, columns):
        if all(c in HOT or c not in self._info["columns"] for c in columns):
            return super().get_columns(columns)
        if self.record_count == 0:
            return self.take_rows([], columns)
        return pd.concat(self.iter_batches(columns))

    def get_all(self):
        if sum(self._info["memory"].values()) * self.record_count > 1024 * 2**20 * len(self._hashes):
            from tools.runtime import ResourceLimitError
            raise ResourceLimitError("整表展开超过 1024 MiB，请限定范围或按列读取")
        return self.get_columns(self._info["columns"])

    @cached_property
    def _locations(self):
        return pd.Index(self._df["patent_number"])

    def lookup_numbers(self, numbers, columns=None):
        positions = self._locations.get_indexer_for(list(numbers))
        return self.take_rows(np.unique(positions[positions >= 0]), columns)

    def query(self, *args, columns=None, **filters):
        if not args and not any(filters.values()):
            return self.get_all() if columns is None else self.get_columns(columns)
        if not filters.get("text_query") and len(args) < 5:
            selection = super().query(*args, columns=["patent_number"], **filters)
            view = self._scope_view(self._df.loc[selection.index], len(selection))
            return view.get_all() if columns is None else view.get_columns(columns)
        matches = []
        for batch in self.iter_batches([*self._df.columns, "title", "abstract"]):
            view = copy(self)
            view._df = batch
            matches.append(PatentDataStore.query(view, *args, columns=["patent_number"], **filters))
        selected = self._df.loc[pd.concat(matches).index] if matches else self._df
        view = self._scope_view(selected, len(selected))
        return view.get_all() if columns is None else view.get_columns(columns)

    def filtered(self, **filters):
        selected = self.query(columns=list(self._df), **filters)
        return self._scope_view(selected, len(selected))

    def filtered_by_scope(self, scope):
        from patent_agent.domain import AnalysisScope
        scope = scope if isinstance(scope, AnalysisScope) else AnalysisScope.model_validate(scope)
        if not scope.text_query or self.is_empty:
            return super().filtered_by_scope(scope)
        matches = []
        for batch in self.iter_batches(["patent_number", "title", "abstract"]):
            view = copy(self)
            view._df = batch
            matches.append(PatentDataStore.filtered_by_scope(view, {"text_query": scope.text_query})._df)
        selected = self._df.loc[pd.concat(matches).index]
        view = self._scope_view(selected, len(selected))
        return view.filtered_by_scope(scope.model_copy(update={"text_query": ""}))

