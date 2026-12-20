"""Bounded comparisons for explicit publication numbers, never fuzzy matches."""

from itertools import combinations
import re

from mcp.types import Tool
from models.analysis_results import GenericAnalysisResult
from tools.advanced_tools import _claim_items
from tools.base import tool_registry
from tools.runtime import ResourceLimitError, run_cpu


COMPARE = Tool(
    name="compare_patents",
    description=(
        "按请求顺序比较 2–5 件不同的公开文献，返回基础字段、摘要词面、IPC 和可核查的权利要求要素、逐对差异及证据路径。"
        "只查原文用 read_patent_details。只读，缺失或歧义的公开号单独标注，证据不足时跳过该层。"
        '示例: {"patent_numbers":["US123A1","US124B2"],"features":["battery"]}。'
        "算法: literal-comparison v1。禁止结论: 侵权、等同、有效性或新颖性认定。"
    ),
    inputSchema={
        "type": "object", "additionalProperties": False, "required": ["patent_numbers"],
        "properties": {
            "patent_numbers": {
                "description": "包含版本后缀的完整公开号，精确匹配，顺序决定比较方向",
                "type": "array", "minItems": 2, "maxItems": 5, "uniqueItems": True,
                "items": {"type": "string", "pattern": r"^\S(?:.*\S)?$", "maxLength": 80},
            },
            "features": {
                "description": "在摘要和已核验结构的权利要求中逐项查找的字面特征，不推断语义等价",
                "type": "array", "maxItems": 20, "uniqueItems": True, "default": [],
                "items": {"type": "string", "pattern": r"\S", "maxLength": 100},
            },
        },
    },
)


def _verified(row):
    # The dataset gate permits incomplete individual documents. Never render
    # their unverified fragments as structured claim evidence.
    if not (row["kind_code"] or re.search(r"[A-Z]\d?$", row["patent_number"], re.I)):
        return False
    claims = _claim_items(row.get("claims_json"))
    return bool(claims) and all(
        c.get("structure_status") in {"verified", "source_structured"}
        and str(c.get("structure_source") or "").strip()
        and not str(c.get("claim_id", "")).startswith("localized_blob:")
        and str(c.get("number", "")).isdigit()
        and str(c.get("language") or "").strip().lower() not in {"", "und", "unknown"}
        and isinstance(c.get("is_independent"), bool)
        and isinstance(c.get("depends_on"), list)
        and str(c.get("text") or "").strip()
        for c in claims
    )


def _difference(left, right):
    if not left or not right:
        return {"status": "insufficient_evidence"}
    a, b = set(left), set(right)
    return {"common": sorted(a & b), "left_only": sorted(a - b), "right_only": sorted(b - a)}


def _terms(text):
    return re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.casefold())


async def compare_patents(store, patent_numbers, features=(), *, snapshot=None):
    frame = await run_cpu(store.lookup_numbers, patent_numbers) if hasattr(store, "lookup_numbers") else store.get_all()
    claim_tool = tool_registry.get_tool("analyze_claim_elements")
    gate = await run_cpu(claim_tool.availability, store)
    documents, qualified = [], []
    for number in patent_numbers:
        doc = {"patent_number": number, "status": "not_found"}
        documents.append(doc)
        if "patent_number" not in frame:
            continue
        hits = frame[frame["patent_number"] == number]
        if len(hits) != 1:
            if len(hits):
                doc["status"] = "ambiguous"
            continue
        row = hits.iloc[0].to_dict()
        doc.update(status="found", source=f"record://{number}", claims_status="insufficient_evidence")
        for key in ("title", "applicants", "publication_date", "kind_code", "abstract", "ipc"):
            value = row.get(key)
            doc[key] = value if store._has_value(value) else None
        doc["ipc"] = store._split_values(doc["ipc"])
        doc["evidence"] = {
            "basic": "source_fields",
            "abstract": "literal" if doc["abstract"] else "insufficient_evidence",
            "ipc": "source_codes" if doc["ipc"] else "insufficient_evidence",
            "claims": "insufficient_evidence",
        }
        doc["missing_fields"] = [k for k, v in doc.items() if v is None or v == []]
        if doc["abstract"]:
            doc["abstract_matches"] = [f for f in features if f.casefold() in doc["abstract"].casefold()]
        if gate["available"] and _verified({**row, "kind_code": doc["kind_code"]}):
            qualified.append(number)

    if qualified:
        try:
            result = await claim_tool.run(store, patent_numbers=qualified, product_features=list(features))
            by_number = {item["patent_number"]: item["claims"] for item in result.data}
        except ResourceLimitError:
            raise
        except (ValueError, TypeError):
            gate["reason"] = "权利要求解析未通过，保留基础比较"
            by_number = {}
            qualified = []
        for doc in documents:
            claims = by_number.get(doc["patent_number"])
            if claims:
                doc.update(claims=claims, claims_status="structured_draft")
                doc["evidence"]["claims"] = "structured_draft"

    pairs = []
    for a, b in combinations(documents, 2):
        def elements(doc):
            return [part["text"] for c in doc.get("claims", []) for part in c["elements"]]

        pairs.append({
            "left": a["patent_number"], "right": b["patent_number"],
            "ipc": _difference(a.get("ipc"), b.get("ipc")),
            "abstract_tokens": _difference(_terms(a.get("abstract") or ""), _terms(b.get("abstract") or "")),
            "claim_elements": _difference(elements(a), elements(b)),
        })

    if snapshot is None:
        snapshot = await run_cpu(store.snapshot)
    return GenericAnalysisResult(
        result_type="patent_comparison", data=documents, pairs=pairs,
        summary=f"命中 {sum(d['status'] == 'found' for d in documents)}/{len(documents)} 件，结构化权利要求可用 {len(qualified)} 件。",
        methodology="按完整公开号定位。摘要按英文数字词与汉字单字比较，权利要求按要素原文字面比较。",
        evidence_level="source_fields_and_literal_draft",
        result_metadata={"dataset_version_id": snapshot.version_id, "claim_gate": gate["reason"]},
        warnings=["缺失层不参与该项比较。词面差异与匹配仅供人工复核。"],
        unsupported_conclusions=["侵权、等同、有效性或新颖性判断"],
    )
