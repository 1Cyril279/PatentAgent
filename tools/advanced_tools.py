"""Auditable portfolio, network, family, strategy, monitoring and claim tools."""

from __future__ import annotations

import asyncio
import errno
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from itertools import combinations
from tools.runtime import ResourceLimitError, checkpoint
from datetime import datetime, timedelta, timezone
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
from typing import Any

import numpy as np
import pandas as pd

from engine.entity_resolution import resolve_semicolon_names
from models.analysis_results import GenericAnalysisResult
from storage.datastore import PatentDataStore
from tools.base import Tool, tool_registry


def _values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [item.strip() for item in value.split(";") if item.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    return []


def _year(value: Any) -> int | None:
    match = re.match(r"(\d{4})", str(value or ""))
    return int(match.group(1)) if match else None


def _office(value: Any) -> str:
    match = re.match(r"([A-Za-z]{2})", re.sub(r"[^A-Za-z0-9]", "", str(value or "")))
    return match.group(1).upper() if match else "UNKNOWN"


def _rows(storage, columns):
    for batch in storage.iter_batches(columns):
        checkpoint()
        names = list(batch)
        for values in batch.itertuples(index=False, name=None):
            yield dict(zip(names, values))


@lru_cache(maxsize=16384)
def _resolved(raw, role):
    return tuple((item.entity_id, item.canonical_name, item.original_name)
                 for item in resolve_semicolon_names(raw, role))


def _party_names(row: pd.Series, entity_type: str) -> list[tuple[str, str, str]]:
    """Return entity_id, canonical name and raw alias without inventing party roles."""
    if entity_type in {"applicant", "inventor"}:
        raw_field = "applicants" if entity_type == "applicant" else "inventors"
        raw = row.get(raw_field, "")
        if isinstance(raw, str):
            return list(_resolved(raw, entity_type))
        resolved = resolve_semicolon_names(raw, entity_type)
        return [(item.entity_id, item.canonical_name, item.original_name) for item in resolved]
    json_field = {
        "assignee": "assignee_parties_json",
        "owner": "current_rights_holder_parties_json",
    }[entity_type]
    try:
        parties = json.loads(str(row.get(json_field, "") or "[]"))
    except (TypeError, ValueError, json.JSONDecodeError):
        parties = []
    names = [item.get("name", "") for item in parties if isinstance(item, dict)]
    resolved = resolve_semicolon_names(names, entity_type)
    return [(item.entity_id, item.canonical_name, item.original_name) for item in resolved]


_ENTITY_MEMORY_LIMIT = 16_384


def _resolved_parties(record, entity_type, parents):
    for entity_id, canonical, alias in _party_names(record, entity_type):
        name = parents.get(entity_id.casefold()) or parents.get(canonical.casefold())
        if name:
            entity_id = "parent:" + hashlib.sha256(name.casefold().encode()).hexdigest()[:20]
        yield entity_id, name or canonical, alias, name


def _disk_leaders(storage, columns, entity_type, parents, metric, top_n):
    """Rank on disk in original encounter order, never truncate local partitions."""
    def space(folder):
        if shutil.disk_usage(folder).free < 32 * 2**20:
            raise ResourceLimitError("主体排名临时磁盘空间不足，请释放空间后重试")

    try:
        with tempfile.TemporaryDirectory(prefix="pa-entities-") as folder:
            space(folder)
            with closing(sqlite3.connect(Path(folder) / "rank.sqlite")) as db:
                # Private disposable scratch table, never used for published evidence.
                db.executescript("""
                    PRAGMA journal_mode=OFF;
                    PRAGMA temp_store=FILE;
                    PRAGMA cache_size=-8192;
                    CREATE TABLE totals(id TEXT UNIQUE, name TEXT, score INTEGER);
                    CREATE TABLE seen(id TEXT, value TEXT, PRIMARY KEY(id,value)) WITHOUT ROWID;
                """)
                unique = metric in {"publications", "families"}
                for i, record in enumerate(_rows(storage, columns)):
                    if i % 4096 == 0:
                        checkpoint()
                        space(folder)
                    key = str(record.get("patent_number", ""))
                    if metric == "families":
                        key = str(record.get("family_id", "") or key)
                    amount = 1
                    if metric == "grants":
                        amount = int(bool(str(record.get("grant_date", "")).strip()))
                    elif metric == "citations":
                        amount = len(_values(record.get("forward_citations")))
                    counted = set()
                    for ident, name, _, _ in _resolved_parties(record, entity_type, parents):
                        if ident in counted:
                            continue
                        counted.add(ident)
                        if unique and not db.execute(
                            "INSERT OR IGNORE INTO seen VALUES (?,?)", (ident, key)
                        ).rowcount:
                            continue
                        db.execute(
                            "INSERT INTO totals VALUES (?,?,?) ON CONFLICT(id) "
                            "DO UPDATE SET score=score+excluded.score", (ident, name, amount)
                        )

                def interrupt():
                    try:
                        checkpoint()
                    except asyncio.CancelledError:
                        return 1
                    return 0

                db.set_progress_handler(interrupt, 32768)
                winners = db.execute(
                    "SELECT id FROM totals ORDER BY score DESC, name, rowid LIMIT ?", (top_n,)
                ).fetchall()
                return {row[0] for row in winners}
    except (OSError, sqlite3.Error) as exc:
        checkpoint()
        if getattr(exc, "errno", None) == errno.ENOSPC or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise ResourceLimitError("主体排名临时磁盘空间不足，请释放空间后重试") from exc
        raise


class EntityPortfolioTool(Tool):
    name = "analyze_entity_portfolio"
    description = "按规范化申请人、受让人、当前权利人或发明人统计组合排名、年度公开趋势与 IPC 构成。"
    parameters = {
        "entity_type": {"type": "string", "enum": ["applicant", "assignee", "owner", "inventor"], "default": "applicant"},
        "metric": {"type": "string", "enum": ["publications", "families", "grants", "citations"], "default": "publications"},
        "top_n": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
        "group_by_parent": {"type": "boolean", "default": False},
        "reviewed_parent_map": {"type": "array", "maxItems": 500, "items": {"type": "object"}, "default": []},
    }
    required_fields = ("patent_number",)
    optional_fields = ("applicants", "inventors", "family_members", "forward_citations")
    methodology = "确定性名称规范化后的实体组合描述统计；不自动进行母子公司或并购历史归并。"

    async def execute(
        self, storage: PatentDataStore, entity_type="applicant",
        metric="publications", top_n=20, group_by_parent=False,
        reviewed_parent_map=[],
    ):
        role_field = {
            "applicant": "applicants", "inventor": "inventors",
            "assignee": "assignee_parties_json", "owner": "current_rights_holder_parties_json",
        }[entity_type]
        if storage.field_coverage(role_field) == 0:
            raise ValueError(f"当前数据没有可区分的 {entity_type} 角色字段")
        metric_field = {
            "families": "family_members", "grants": "grant_date",
            "citations": "forward_citations",
        }.get(metric)
        if metric_field and storage.field_coverage(metric_field) == 0:
            raise ValueError(f"指标 {metric} 需要来源字段 {metric_field}")
        columns = ["patent_number", "publication_date", "date", "ipc", "family_id", "grant_date",
                   "forward_citations", {"applicant": "applicants", "inventor": "inventors",
                   "assignee": "assignee_parties_json", "owner": "current_rights_holder_parties_json"}[entity_type]]
        parent_map = {}
        for mapping in reviewed_parent_map or []:
            if not isinstance(mapping, dict) or mapping.get("reviewed") is not True:
                continue
            parent_name = str(mapping.get("parent_name", "") or "").strip()
            child = str(
                mapping.get("entity_id", "") or mapping.get("canonical_name", "") or ""
            ).strip()
            if parent_name and child:
                parent_map[child.casefold()] = parent_name
        parents = parent_map if group_by_parent else {}

        def aggregate(selected=None):
            rows: dict[str, dict] = {}
            unresolved = 0
            for record in _rows(storage, columns):
                parties = list(_resolved_parties(record, entity_type, parents))
                if not parties:
                    unresolved += 1
                    continue
                if selected is not None:
                    parties = [party for party in parties if party[0] in selected]
                    if not parties:
                        continue
                family_key = str(record.get("family_id", "") or record.get("patent_number", ""))
                year = _year(record.get("publication_date", record.get("date")))
                ipc = sorted({code[:4].upper() for code in _values(record.get("ipc")) if len(code) >= 4})
                seen_record_entities = set()
                for resolved_id, canonical, alias, parent_name in parties:
                    if selected is None and len(rows) >= _ENTITY_MEMORY_LIMIT and resolved_id not in rows:
                        return None, 0
                    item = rows.setdefault(resolved_id, {
                        "entity_id": resolved_id,
                        "canonical_name": parent_name or canonical,
                        "aliases": set(), "record_ids": set(), "families": set(),
                        "grants": 0, "citations": 0, "yearly": Counter(), "ipc": Counter(),
                        "parent_group": parent_name,
                    })
                    item["aliases"].add(alias)
                    if resolved_id in seen_record_entities:
                        continue
                    seen_record_entities.add(resolved_id)
                    item["record_ids"].add(str(record.get("patent_number", "")))
                    item["families"].add(family_key)
                    item["grants"] += bool(str(record.get("grant_date", "")).strip())
                    item["citations"] += len(_values(record.get("forward_citations")))
                    if year:
                        item["yearly"][year] += 1
                    item["ipc"].update(ipc)
            return rows, unresolved

        rows, unresolved = aggregate()
        if rows is None:
            selected = _disk_leaders(storage, columns, entity_type, parents, metric, top_n)
            rows, unresolved = aggregate(selected)
        metric_key = {"publications": "record_count", "families": "family_count", "grants": "grant_count", "citations": "forward_citation_count"}[metric]
        output = []
        # Rank complete global counts before rendering aliases or IPC evidence.
        def rank(item):
            value = {"publications": len(item["record_ids"]), "families": len(item["families"]),
                     "grants": item["grants"], "citations": item["citations"]}[metric]
            return -value, item["canonical_name"]

        winners = heapq.nsmallest(top_n, rows.values(), key=rank)
        rows.clear()
        for item in winners:
            rendered = {
                "entity_id": item["entity_id"], "canonical_name": item["canonical_name"],
                "aliases": sorted(item["aliases"]), "record_count": len(item["record_ids"]),
                "family_count": len(item["families"]), "grant_count": item["grants"],
                "forward_citation_count": item["citations"],
                "yearly_publications": [{"year": year, "count": count} for year, count in sorted(item["yearly"].items())],
                "top_ipc_subclasses": [{"ipc": code, "count": count} for code, count in item["ipc"].most_common(10)],
                "resolution_confidence": "high", "parent_group": item["parent_group"],
            }
            rendered["metric_value"] = rendered[metric_key]
            output.append(rendered)
        warnings = []
        if group_by_parent and not parent_map:
            warnings.append("未提供 reviewed=true 的母子公司映射，group_by_parent 未执行；结果保持法律实体粒度。")
        if metric == "citations":
            warnings.append("仅统计来源明确提供的外部前向被引字段；后向参考文献未被当作影响力。")
        return GenericAnalysisResult(
            result_type="entity_portfolio", data=output[:top_n], warnings=warnings,
            summary=f"按 {entity_type}/{metric} 输出 {min(top_n, len(output))} 个规范实体。",
            result_metadata={
                "entity_type": entity_type, "metric": metric,
                "parent_grouping_applied": bool(group_by_parent and parent_map),
                "reviewed_parent_mapping_count": len(parent_map),
                "entity_resolution_version": "deterministic-v1",
                "unresolved_record_count": unresolved, "low_confidence_mapping_count": 0,
                "analyzed_record_count": storage.record_count,
            },
        )


def _concentration_metrics(weights: list[float]) -> dict[str, float]:
    values = np.array([value for value in weights if value > 0], dtype=float)
    if not len(values):
        return {"cr3": 0.0, "cr5": 0.0, "cr10": 0.0, "hhi": 0.0, "gini": 0.0, "shannon_entropy": 0.0, "effective_entities": 0.0}
    shares = np.sort(values / values.sum())[::-1]
    ascending = np.sort(values)
    n = len(values)
    gini = (2 * np.sum(np.arange(1, n + 1) * ascending) / (n * ascending.sum())) - (n + 1) / n
    entropy = -float(np.sum(shares * np.log(shares)))
    return {
        "cr3": round(float(shares[:3].sum()), 6), "cr5": round(float(shares[:5].sum()), 6),
        "cr10": round(float(shares[:10].sum()), 6), "hhi": round(float(np.sum(shares ** 2)), 6),
        "gini": round(float(max(0, gini)), 6), "shannon_entropy": round(entropy, 6),
        "effective_entities": round(float(math.exp(entropy)), 4),
    }


def _dimension_values(row: pd.Series, dimension: str) -> list[str]:
    if dimension == "applicant":
        return [item[1] for item in _party_names(row, "applicant")]
    if dimension == "ipc":
        return sorted({code[:4].upper() for code in _values(row.get("ipc")) if len(code) >= 4})
    return [_office(row.get("patent_number"))]


def _bootstrap(df, dimension, repetitions, seed):
    """Reproduce the integer draws without re-parsing a frame on each draw."""
    from scipy.sparse import csr_matrix
    from array import array
    ids = {}
    offsets = array("i", [0])
    indices = array("i")
    fractions = array("d")
    for row in df.itertuples(index=False):
        values = _dimension_values(row._asdict(), dimension)
        for value in values:
            indices.append(ids.setdefault(value, len(ids)))
            fractions.append(1 / len(values))
        offsets.append(len(indices))
    weights = csr_matrix((fractions, indices, offsets), shape=(len(df), len(ids)))
    rng = np.random.default_rng(seed)
    samples = []
    for _ in range(repetitions):
        checkpoint()
        frequencies = np.zeros(len(df), dtype=np.int64)
        for start in range(0, len(df), 65536):
            checkpoint()
            draws = rng.integers(0, len(df), min(65536, len(df) - start))
            np.add.at(frequencies, draws, 1)
        totals = frequencies @ weights
        values = totals[totals > 0]
        # Preserve the legacy reduction order at six-decimal rounding boundaries.
        shares = np.sort(values / values.sum())[::-1] if len(values) else values
        samples.append(round(float(np.sum(shares ** 2)), 6))
    return [round(float(np.quantile(samples, q)), 6) for q in (.025, .975)]


class ConcentrationTool(Tool):
    name = "analyze_concentration"
    description = "计算申请人、IPC 小类或主公开号首次公开局的 CRn、HHI、Gini 与 Shannon 有效主体数。"
    parameters = {
        "dimension": {"type": "string", "enum": ["applicant", "ipc", "publication_office"], "default": "applicant"},
        "count_mode": {"type": "string", "enum": ["publications", "families"], "default": "publications"},
        "bootstrap_samples": {"type": "integer", "minimum": 0, "maximum": 1000, "default": 200},
    }
    required_fields = ("patent_number",)
    optional_fields = ("applicants", "ipc", "family_members")
    methodology = "多值维度按每件记录分数计数，报告 CR3/5/10、HHI、Gini、Shannon entropy 和 bootstrap HHI 稳定区间。"

    @staticmethod
    def _weights(df: pd.DataFrame, dimension: str) -> Counter:
        counts: Counter = Counter()
        for row in df.itertuples(index=False):
            values = _dimension_values(row._asdict(), dimension)
            if not values:
                continue
            fractional = 1 / len(values)
            for value in values:
                counts[value] += fractional
        return counts

    async def execute(self, storage, dimension="applicant", count_mode="publications", bootstrap_samples=200):
        df = storage.get_columns(["patent_number", "applicants", "ipc", "family_id", "year"])
        if count_mode == "families":
            keys = df.get("family_id", pd.Series("", index=df.index)).fillna("").astype(str)
            keys = keys.where(keys.str.strip().ne(""), df["patent_number"].astype(str))
            df = df.loc[~keys.duplicated(keep="first")]
        counts = self._weights(df, dimension)
        overall = _concentration_metrics(list(counts.values()))
        yearly = []
        for year, group in df.dropna(subset=["year"]).groupby("year"):
            metrics = _concentration_metrics(list(self._weights(group, dimension).values()))
            yearly_interval = None
            if bootstrap_samples and len(group) >= 2:
                yearly_interval = _bootstrap(group, dimension, bootstrap_samples, 42 + int(year))
            yearly.append({
                "year": int(year), "record_count": len(group), **metrics,
                "hhi_bootstrap_95pct": yearly_interval,
            })
        interval = None
        if bootstrap_samples and len(df) >= 2:
            interval = _bootstrap(df, dimension, bootstrap_samples, 42)
        leaders = [{"entity": key, "fractional_count": round(value, 4)} for key, value in counts.most_common(20)]
        return GenericAnalysisResult(
            result_type="concentration", data=[{"scope": "overall", "record_count": len(df), **overall, "hhi_bootstrap_95pct": interval}],
            summary=f"{dimension} 集中度基于 {len(df)} 个{count_mode}计数单元。",
            result_metadata={
                "dimension": dimension, "count_mode": count_mode, "fractional_multi_assignment": True,
                "entity_resolution_version": "deterministic-v1", "bootstrap_samples": bootstrap_samples,
                "yearly_metrics": yearly, "leaders": leaders, "display_leader_limit": 20,
                "metrics_use_full_distribution": True,
                "formulas": {
                    "cr_n": "sum of n largest fractional shares",
                    "hhi": "sum(share_i^2)",
                    "gini": "2*sum(i*x_i)/(n*sum(x))-(n+1)/n",
                    "shannon_entropy": "-sum(share_i*ln(share_i))",
                    "effective_entities": "exp(shannon_entropy)",
                },
                "analyzed_record_count": len(df),
            },
            warnings=["集中度拐点仅是待解释现象；研发实力、市场份额和竞争行为需用非专利信息复核。"],
        )


class CitationNetworkTool(Tool):
    name = "analyze_citation_network"
    description = "区分数据集内部与外部引证边，描述关键节点、共引、文献耦合和引证年龄。"
    parameters = {"top_n": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20}}
    required_fields = ("patent_number", "backward_citations")
    optional_fields = ("family_members", "applicants", "publication_date")
    methodology = "引用方向为 citing→cited；内部边参与网络统计，外部未解析边只报告覆盖，不把后向参考数量称为影响力。"

    async def execute(self, storage, top_n=20):
        import networkx as nx
        from engine.citation import build_citation_graph, compute_technology_cycle_time, find_key_patents
        from tools.search_tool import _row_to_pseudo_patent
        audit = storage.audit()["internal_citation_network"]
        from engine.citation import compact_graph
        if compact_graph(storage):
            from engine.sparse_citation import analyze_sparse
            (key_patents, internal_edges, external_count, participants, coupling, co_citation,
             path_allowed, key_paths, path_warning, cycle, row_for) = analyze_sparse(storage, top_n, audit)
            known_count = storage.record_count
        else:
            columns = ["patent_number", "title", "publication_date", "date", "applicants", "ipc",
                       "publication_numbers", "family_members", "cited_refs", "backward_citations"]
            row_by_number = {}
            patents = []
            for row in _rows(storage, columns):
                patent = _row_to_pseudo_patent(row)
                patents.append(patent)
                row_by_number[patent.patent_number] = {
                    key: row.get(key, "") for key in ("applicants", "ipc", "publication_date")
                }
            graph = build_citation_graph(patents)
            known = {p.patent_number for p in patents}
            internal_edges = [(u, v) for u, v in graph.edges() if u in known and v in known]
            external_edges = [(u, v) for u, v in graph.edges() if v not in known]
            coupling: Counter = Counter()
            co_citation: Counter = Counter()
            refs_by_patent = {node: set(graph.successors(node)) for node in known if node in graph}
            cited_by: defaultdict[str, set] = defaultdict(set)
            for source, refs in refs_by_patent.items():
                for ref in refs:
                    cited_by[ref].add(source)
            pairs = sum(math.comb(len(group), 2) for groups in (cited_by, refs_by_patent)
                        for group in groups.values())
            if pairs > 2_000_000:
                raise ResourceLimitError(f"共引和耦合需处理 {pairs:,} 对，超过 200 万对预算，请缩小范围")
            internal_graph = graph.subgraph(known).copy()
            key_patents = find_key_patents(internal_graph, top_k=top_n)
            for groups, output in ((cited_by, coupling), (refs_by_patent, co_citation)):
                for group in groups.values():
                    checkpoint()
                    output.update(combinations(sorted(group), 2))
            path_allowed = audit["edge_resolution_rate"] >= .2 and len(internal_edges) >= 2
            key_paths = []
            path_warning = ""
            if path_allowed and nx.is_directed_acyclic_graph(internal_graph):
                path = nx.algorithms.dag.dag_longest_path(internal_graph)
                if len(path) >= 2:
                    key_paths.append({"method": "dag_longest_path", "patent_numbers": path})
            elif path_allowed:
                path_warning = "内部网络含环，未将任意破环结果包装为关键路径。"
            external_count = len(external_edges)
            participants = sum(bool(refs) for refs in refs_by_patent.values())
            known_count = len(known)
            cycle = compute_technology_cycle_time(internal_graph)
            row_for = row_by_number.__getitem__
        self_citations = 0
        by_applicant, by_office, by_ipc = Counter(), Counter(), Counter()
        citation_ages = []
        for i, (citing, cited) in enumerate(internal_edges):
            if not i % 8192:
                checkpoint()
            source_row, target_row = row_for(citing), row_for(cited)
            source_entities = {item[0] for item in _party_names(source_row, "applicant")}
            target_entities = {item[0] for item in _party_names(target_row, "applicant")}
            if source_entities & target_entities:
                self_citations += 1
            by_applicant.update(item[1] for item in _party_names(source_row, "applicant"))
            by_office[_office(citing)] += 1
            by_ipc.update({code[:4].upper() for code in _values(source_row.get("ipc")) if len(code) >= 4})
            citing_year, cited_year = _year(source_row.get("publication_date")), _year(target_row.get("publication_date"))
            if citing_year and cited_year and citing_year >= cited_year:
                citation_ages.append(citing_year - cited_year)
        return GenericAnalysisResult(
            result_type="citation_network", data=key_patents,
            summary=f"解析 {len(internal_edges)} 条内部边和 {external_count} 条外部未闭合边。",
            result_metadata={
                "internal_edge_count": len(internal_edges), "external_edge_count": external_count,
                "edge_resolution_rate": audit["edge_resolution_rate"],
                "node_participation_rate": round(participants / max(1, known_count), 4),
                "family_collapse_enabled": True, "family_coverage": storage.field_coverage("family_members"),
                "technology_cycle_time_years_internal": round(cycle, 4),
                "bibliographic_coupling_pairs": [{"left": p[0], "right": p[1], "shared_references": n} for p, n in coupling.most_common(top_n)],
                "co_citation_pairs": [{"left": p[0], "right": p[1], "co_cited_count": n} for p, n in co_citation.most_common(top_n)],
                "self_citation_count": self_citations,
                "self_citation_rate_internal": round(self_citations / max(1, len(internal_edges)), 4),
                "citation_age_years": {
                    "count": len(citation_ages),
                    "median": round(float(np.median(citation_ages)), 4) if citation_ages else None,
                },
                "citation_distributions": {
                    "citing_applicants": [{"value": k, "count": v} for k, v in by_applicant.most_common(top_n)],
                    "citing_publication_offices": [{"value": k, "count": v} for k, v in by_office.most_common(top_n)],
                    "citing_ipc_subclasses": [{"value": k, "count": v} for k, v in by_ipc.most_common(top_n)],
                },
                "key_paths": key_paths,
                "key_path_conclusions_enabled": bool(key_paths), "analyzed_record_count": storage.record_count,
            },
            warnings=([] if path_allowed else ["开放网络门禁未通过；关键节点仅作内部描述，不输出关键路径或影响力结论。"]) + ([path_warning] if path_warning else []),
        )


class FamilyGeographyTool(Tool):
    name = "analyze_family_geography"
    description = "分别统计优先权来源地、主公开号首次公开局、同族覆盖局、指定国与可用的当前有效地域。"
    parameters = {"top_n": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30}}
    required_fields = ("patent_number",)
    optional_fields = ("priority_numbers", "family_members", "legal_status")
    methodology = "各地域口径分栏统计；PN 前缀只代表公开局，绝不代替市场覆盖或有效权利地域。"

    async def execute(self, storage, top_n=30):
        columns = ["priority_numbers", "patent_number", "family_members", "designated_states",
                   "legal_status", "jurisdiction"]
        priority, first, family, designated, active = Counter(), Counter(), Counter(), Counter(), Counter()
        for row in _rows(storage, columns):
            priority.update({_office(value) for value in _values(row.get("priority_numbers"))})
            first[_office(row.get("patent_number"))] += 1
            family.update({_office(value) for value in _values(row.get("family_members"))})
            designated.update({_office(value) for value in _values(row.get("designated_states"))})
            if str(row.get("legal_status", "")).lower() in {"active", "granted", "patented case"}:
                jurisdiction = str(row.get("jurisdiction", "") or "").strip().upper()
                if jurisdiction:
                    active[jurisdiction] += 1
        capabilities = storage.audit().get("source_capabilities", {})
        current_status_authoritative = any(
            bool(item.get("current_legal_status")) for item in capabilities.values()
            if isinstance(item, dict)
        ) and storage.field_coverage("legal_status_as_of") >= .8 and storage.field_coverage("jurisdiction") >= .8
        def rendered(counter):
            return [{"office_or_jurisdiction": key, "count": value} for key, value in counter.most_common(top_n)]
        return GenericAnalysisResult(
            result_type="family_geography", data=[
                {"dimension": "priority_origin", "values": rendered(priority)},
                {"dimension": "first_publication_office", "values": rendered(first)},
                {"dimension": "family_publication_offices", "values": rendered(family)},
                {"dimension": "designated_states", "values": rendered(designated)},
                {"dimension": "current_active_rights_jurisdictions", "values": rendered(active) if current_status_authoritative else []},
            ],
            summary="地域布局按五种互不替代的来源口径分开报告。",
            result_metadata={
                "current_status_authoritative": current_status_authoritative,
                "legal_status_as_of_coverage": storage.field_coverage("legal_status_as_of"),
                "jurisdiction_coverage": storage.field_coverage("jurisdiction"),
                "analyzed_record_count": storage.record_count,
            },
            warnings=["主公开号首次公开局和同族公开局不代表出口意向、市场吸引力或当前有效权利地域。"] + ([] if current_status_authoritative else ["来源不具备权威当前法律状态能力，未输出当前有效权利地域。"]),
        )


class SearchStrategyAuditTool(Tool):
    name = "audit_search_strategy"
    description = "比较版本化关键词/IPC/申请人检索策略的返回集、增量、独有记录、已知专利回查和滚雪球候选。"
    parameters = {
        "strategies": {"type": "array", "maxItems": 10, "items": {"type": "object"}, "required": True},
        "known_patent_numbers": {"type": "array", "maxItems": 100, "items": {"type": "string"}, "default": []},
        "review_labels": {"type": "array", "maxItems": 500, "items": {"type": "object"}, "default": []},
        "random_audit_sample_size": {"type": "integer", "minimum": 0, "maximum": 200, "default": 20},
        "top_k": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 200},
    }
    required_fields = ("patent_number", "title", "abstract")
    optional_fields = ("ipc", "family_members", "backward_citations")
    methodology = "在同一词法检索基线上对版本化策略做集合差异审计；已知专利回查率不是总体查全率。"

    async def execute(
        self, storage, strategies, known_patent_numbers=[], review_labels=[],
        random_audit_sample_size=20, top_k=200,
    ):
        from tools.search_tool import _get_searcher
        if not strategies or any(not isinstance(item, dict) or not str(item.get("query", "")).strip() for item in strategies):
            raise ValueError("每个 strategies 项必须包含非空 query")
        searcher = _get_searcher(storage, "lexical")
        known = {str(item) for item in (known_patent_numbers or [])}
        versions, previous = [], set()
        all_sets = []
        for index, strategy in enumerate(strategies, 1):
            query = str(strategy["query"]).strip()
            results = searcher.hybrid_search(
                query=query, top_k=top_k,
                ipc_filter=strategy.get("ipc_filter"),
                applicant_filter=strategy.get("applicant_filter"),
                year_range=tuple(strategy["year_range"]) if strategy.get("year_range") else None,
            )
            ids = [item.patent_number for item in results]
            hit_set = set(ids)
            version_payload = {key: strategy[key] for key in sorted(strategy)}
            versions.append({
                "version": index, "name": strategy.get("name", f"v{index}"),
                "strategy_hash": hashlib.sha256(json.dumps(version_payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                "query": query, "returned_count": len(ids), "total_hits_exact": False,
                "incremental_records": sorted(hit_set - previous),
                "removed_records": sorted(previous - hit_set),
                "known_patents_found": sorted(known & hit_set),
                "known_patent_recovery_ratio": round(len(known & hit_set) / len(known), 4) if known else None,
            })
            all_sets.append(hit_set)
            previous = hit_set
        for index, version in enumerate(versions):
            others = set().union(*(all_sets[:index] + all_sets[index + 1:])) if len(all_sets) > 1 else set()
            version["unique_records"] = sorted(all_sets[index] - others)
        returned_union = set().union(*all_sets)
        labels = {
            str(item.get("patent_number", "")): bool(item.get("relevant"))
            for item in (review_labels or []) if isinstance(item, dict)
            and str(item.get("patent_number", "")).strip()
        }
        reviewed_returned = {key: value for key, value in labels.items() if key in returned_union}
        labeled_missed_relevant = sorted(
            key for key, relevant in labels.items()
            if relevant and key not in returned_union
        )
        all_numbers = []
        if random_audit_sample_size:
            numbers = storage.get_columns(["patent_number"])["patent_number"].astype(str)
            all_numbers = sorted(set(numbers) - returned_union)
        if all_numbers:
            rng = np.random.default_rng(42)
            positions = rng.choice(
                len(all_numbers), size=min(random_audit_sample_size, len(all_numbers)),
                replace=False,
            )
            random_audit_candidates = sorted(all_numbers[int(index)] for index in positions)
        else:
            random_audit_candidates = []
        frame = storage.lookup_numbers(returned_union, [
            "patent_number", "family_members", "backward_citations", "cited_refs"
        ]).set_index("patent_number", drop=False)
        snowball = set()
        for patent_number in set().union(*all_sets):
            if patent_number in frame.index:
                row = frame.loc[patent_number]
                if isinstance(row, pd.DataFrame):
                    row = row.iloc[0]
                snowball.update(_values(row.get("family_members")))
                snowball.update(_values(row.get("backward_citations", row.get("cited_refs"))))
        return GenericAnalysisResult(
            result_type="search_strategy_audit", data=versions,
            summary=f"比较 {len(versions)} 个检索策略版本；命中数均为返回集数量，不是确切全库命中数。",
            result_metadata={
                "known_patent_count": len(known), "snowball_candidates": sorted(snowball)[:500],
                "reviewed_label_count": len(labels),
                "reviewed_returned_precision": (
                    round(sum(reviewed_returned.values()) / len(reviewed_returned), 4)
                    if reviewed_returned else None
                ),
                "labeled_relevant_not_returned": labeled_missed_relevant,
                "random_nonreturned_audit_candidates": random_audit_candidates,
                "expert_recall_benchmark_available": False, "analyzed_record_count": storage.record_count,
            },
            warnings=["已知专利回查率不能表述为查全率；随机漏检审计仍需专家标签样本。"],
        )


class LegalStatusTool(Tool):
    name = "analyze_legal_status"
    description = "在权威来源能力门禁通过后，分开统计当前法律状态与年度法律事件。"
    parameters = {"top_n": {"type": "integer", "minimum": 1, "maximum": 100, "default": 30}}
    required_fields = ("legal_status",)
    optional_fields = ("legal_events",)
    methodology = "当前状态与历史事件分开统计，并保留司法辖区、来源和 as_of；不构成有效性或 FTO 法律意见。"
    deterministic = False

    def _dataset_gate_failures(self, storage):
        failures = super()._dataset_gate_failures(storage)
        capabilities = storage.audit().get("source_capabilities", {})
        if not any(bool(item.get("current_legal_status")) for item in capabilities.values() if isinstance(item, dict)):
            failures.append("来源未声明 current_legal_status 权威能力")
        if storage.field_coverage("legal_status_as_of") < .8:
            failures.append("至少 80% 状态记录需要 legal_status_as_of")
        if storage.field_coverage("jurisdiction") < .8:
            failures.append("至少 80% 状态记录需要明确司法辖区")
        if not storage.adapter_name or storage.adapter_name == "unknown":
            failures.append("法律状态需要可识别的数据来源")
        return failures

    async def execute(self, storage, top_n=30):
        statuses = Counter()
        events = Counter()
        upcoming_candidates = []
        jurisdictions = Counter()
        stale = 0
        now = datetime.now(timezone.utc)
        now_year = now.year
        for row in _rows(storage, ["patent_number", "legal_status", "legal_status_as_of", "jurisdiction", "legal_events_json"]):
            status = row.get("legal_status")
            statuses["unknown" if pd.isna(status) else str(status).strip() or "unknown"] += 1
            jurisdiction = str(row.get("jurisdiction", "") or "unknown").strip().upper()
            jurisdictions[jurisdiction] += 1
            as_of_year = _year(row.get("legal_status_as_of"))
            if not as_of_year or now_year - as_of_year > 1:
                stale += 1
            try:
                items = json.loads(str(row.get("legal_events_json", "") or "[]"))
            except (ValueError, TypeError, json.JSONDecodeError):
                items = []
            for item in items:
                if isinstance(item, dict):
                    events[(_year(item.get("event_date")), str(item.get("event_code", "unknown")))] += 1
                    text = f"{item.get('event_code', '')} {item.get('description', '')}".casefold()
                    date_text = str(item.get("event_date", "") or "")
                    try:
                        event_date = datetime.fromisoformat(date_text[:10]).replace(tzinfo=timezone.utc)
                    except ValueError:
                        event_date = None
                    if event_date and now <= event_date <= now + timedelta(days=366) and any(
                        token in text for token in ("fee", "annuity", "renew", "expire", "年费", "届满")
                    ):
                        upcoming_candidates.append({
                            "patent_number": str(row.get("patent_number", "")),
                            "jurisdiction": jurisdiction,
                            "event_code": str(item.get("event_code", "")),
                            "event_date": date_text,
                        })
        return GenericAnalysisResult(
            result_type="legal_status", data=[{"status": key, "count": int(value)} for key, value in statuses.most_common(top_n)],
            summary=f"统计 {storage.record_count} 件记录的来源时点法律状态。",
            result_metadata={
                "yearly_events": [{"year": year, "event_code": code, "count": count} for (year, code), count in sorted(events.items(), key=lambda item: str(item[0]))],
                "upcoming_fee_or_expiry_event_candidates": upcoming_candidates,
                "jurisdiction_composition": [{"jurisdiction": key, "count": value} for key, value in jurisdictions.most_common()],
                "stale_record_count": stale, "analyzed_record_count": storage.record_count,
            },
            warnings=["法律状态仅代表来源 as_of 时点；跨局状态不可直接比较，不构成可实施、无侵权或权利有效意见。"],
        )


class PatentMonitorTool(Tool):
    name = "monitor_patent_changes"
    description = "保存版本化词法检索基线，并审计新公开、移除记录以及同族、引证、法律事件和申请人字段变化。"
    parameters = {
        "strategy_id": {"type": "string", "required": True},
        "strategy_version": {"type": "integer", "minimum": 1, "required": True},
        "query": {"type": "string", "required": True},
        "top_k": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 500},
        "update_baseline": {"type": "boolean", "default": False},
        "notification_policy": {
            "type": "string", "enum": ["all_changes", "threshold"],
            "default": "all_changes",
        },
        "minimum_event_count": {
            "type": "integer", "minimum": 1, "maximum": 1000, "default": 1,
        },
    }
    required_fields = ("patent_number", "title", "abstract")
    optional_fields = (
        "family_members", "backward_citations", "forward_citations",
        "legal_events", "applicants",
    )
    methodology = "比较持久化策略基线与当前内容版本；预警只表示数据变化，不表示侵权风险。"
    deterministic = False
    requires_confirmation = True

    def _dataset_gate_failures(self, storage):
        failures = super()._dataset_gate_failures(storage)
        if not storage.adapter_name or storage.adapter_name == "unknown":
            failures.append("持续监测必须使用可识别、可重复导入的外部数据源")
        return failures

    cpu_bound = False

    async def execute(self, storage, strategy_id, strategy_version, query, top_k=500,
                      update_baseline=False, notification_policy="all_changes", minimum_event_count=1):
        from patent_agent.application.monitoring import monitor
        return await monitor(self, storage, dict(strategy_id=strategy_id, strategy_version=strategy_version,
            query=query, top_k=top_k, update_baseline=update_baseline,
            notification_policy=notification_policy, minimum_event_count=minimum_event_count))


def _claim_items(value: Any) -> list[dict]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    try:
        parsed = json.loads(str(value or "[]"))
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    except (TypeError, ValueError, json.JSONDecodeError):
        return []


class ClaimElementsTool(Tool):
    name = "analyze_claim_elements"
    description = "生成权利要求依赖树、规则化要素拆分和产品特征词面映射草稿，供专利专业人员复核。"
    parameters = {
        "patent_numbers": {"type": "array", "maxItems": 20, "items": {"type": "string"}, "default": []},
        "product_features": {"type": "array", "maxItems": 100, "items": {"type": "string"}, "default": []},
    }
    required_fields = ("claims_json",)
    optional_fields = ("legal_status", "kind_code")
    methodology = "按来源 claim number/dependency 构树，以标点和连接词进行可逆规则拆分；产品映射仅为词面草稿。"
    requires_confirmation = True

    def _dataset_gate_failures(self, storage):
        failures = super()._dataset_gate_failures(storage)
        if storage.disk_backed and "_claim_quality" in storage.__dict__:
            return failures + storage._claim_quality
        columns = ["kind_code", "patent_number", "claims_json"]
        version_recognized = 0
        structured_claims = 0
        claim_count = 0
        for row in _rows(storage, columns):
            kind = str(row.get("kind_code", "") or "").strip()
            publication = str(row.get("patent_number", "") or "").strip()
            if kind or re.search(r"[A-Z]\d?$", publication, flags=re.I):
                version_recognized += 1
            for claim in _claim_items(row.get("claims_json")):
                claim_count += 1
                language = str(claim.get("language", "") or "").strip().lower()
                if (
                    claim.get("structure_status") in {"verified", "source_structured"}
                    and bool(str(claim.get("structure_source", "")).strip())
                    and not str(claim.get("claim_id", "")).startswith("localized_blob:")
                    and str(claim.get("number", "")).isdigit()
                    and language not in {"", "und", "unknown"}
                    and isinstance(claim.get("is_independent"), bool)
                    and isinstance(claim.get("depends_on"), list)
                ):
                    structured_claims += 1
        total = max(storage.record_count, 1)
        if version_recognized / total < .8:
            failures.append("至少 80% 记录需要可识别的公开/授权版本")
        if claim_count == 0 or structured_claims / claim_count < .8:
            failures.append("至少 80% 权利要求需要编号、语言、独立性和依赖关系结构")
        if storage.disk_backed:
            storage._claim_quality = failures.copy()
        return failures

    async def execute(self, storage, patent_numbers=[], product_features=[]):
        wanted = {str(item) for item in (patent_numbers or [])}
        columns = ["patent_number", "kind_code", "legal_status", "claims_json",
                   "application_number", "publication_date"]
        if (len(wanted) if wanted else storage.record_count) > 2000:
            raise ResourceLimitError("权利要求逐条输出超过 2000 件，请指定公开号或缩小范围")
        df = storage.lookup_numbers(wanted, columns) if wanted else storage.get_columns(columns)
        output = []
        from engine.adapters.common import normalized_application_number
        version_differences = []
        grouped: defaultdict[str, list[dict]] = defaultdict(list)
        for _, row in df.iterrows():
            claims = _claim_items(row.get("claims_json"))
            rendered = []
            for position, claim in enumerate(claims, 1):
                number = int(claim.get("number") or position)
                text = str(claim.get("text", "")).strip()
                parts = [part.strip() for part in re.split(r"[;；]|(?<=。)|\bwherein\b|其中", text, flags=re.I) if part.strip()]
                mappings = []
                for feature in product_features or []:
                    matched = [index + 1 for index, part in enumerate(parts) if str(feature).casefold() in part.casefold()]
                    mappings.append({"feature": str(feature), "matched_element_numbers": matched, "match_method": "literal_substring"})
                rendered.append({
                    "claim_number": number, "is_independent": claim.get("is_independent"),
                    "depends_on": [int(item) for item in claim.get("depends_on", []) if str(item).isdigit()],
                    "language": claim.get("language", "und"),
                    "elements": [{"element_number": index + 1, "text": part} for index, part in enumerate(parts)],
                    "product_feature_mapping_draft": mappings,
                    "source_text_sha256": hashlib.sha256(text.encode()).hexdigest(),
                    "source_evidence_path": (
                        f"record://{row.get('patent_number', '')}/claims_json/"
                        f"claim/{number}"
                    ),
                })
            output.append({
                "patent_number": str(row.get("patent_number", "")),
                "kind_code": str(row.get("kind_code", "") or ""),
                "legal_status": str(row.get("legal_status", "") or ""),
                "claims": rendered,
            })
            group_key = normalized_application_number(row.get("application_number", ""))
            if not group_key:
                continue
            claim_hashes = [
                hashlib.sha256(str(item.get("text", "")).encode()).hexdigest()
                for item in claims
            ]
            grouped[group_key].append({
                "patent_number": str(row.get("patent_number", "")),
                "kind_code": str(row.get("kind_code", "") or ""),
                "claim_hashes": claim_hashes,
                "publication_date": str(row.get("publication_date", "") or ""),
            })
        for group_key, versions in sorted(grouped.items()):
            ordered = sorted([v for v in versions if v["publication_date"]], key=lambda item: (item["publication_date"], item["patent_number"]))
            for left, right in zip(ordered, ordered[1:]):
                if left["publication_date"] == right["publication_date"]:
                    continue  # Date ties do not establish a version order.
                left_hashes, right_hashes = set(left["claim_hashes"]), set(right["claim_hashes"])
                version_differences.append({
                    "version_group": group_key,
                    "from_patent_number": left["patent_number"],
                    "to_patent_number": right["patent_number"],
                    "removed_claim_hashes": sorted(left_hashes - right_hashes),
                    "added_claim_hashes": sorted(right_hashes - left_hashes),
                    "comparison_method": "same_application_chronological_exact_claim_text_sha256",
                    "from_date": left["publication_date"], "to_date": right["publication_date"],
                })
        return GenericAnalysisResult(
            result_type="claim_elements", data=output,
            summary=f"为 {len(output)} 件专利生成可逆的权利要求要素拆分草稿。",
            result_metadata={
                "draft": True, "human_review_required": True,
                "mapping_method": "literal_substring", "analyzed_record_count": len(df),
                "version_differences": version_differences,
            },
            warnings=["本结果是人工复核草稿，不构成侵权、等同、无效或 FTO 结论；必须由专利专业人员审阅。"],
        )


for _tool in (
    EntityPortfolioTool(), ConcentrationTool(), CitationNetworkTool(),
    FamilyGeographyTool(), SearchStrategyAuditTool(), LegalStatusTool(),
    PatentMonitorTool(), ClaimElementsTool(),
):
    tool_registry.register(_tool)
