"""Report export route backed by the report application service."""

import asyncio
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from html import escape
import json

from patent_agent.api.dependencies import get_container
from patent_agent.api.schemas import CreateReportRequest, ExportRequest
from patent_agent.application import ReportService
from patent_agent.infrastructure import AppContainer
from reporting import ReportGenerator


router = APIRouter(prefix="/api", tags=["reports"])


def _structured_preview(result: dict) -> str | None:
    """Render a small, escaped table from persisted structured tool output."""
    rows = None
    for key in ("patents", "data", "top_patents", "items", "results", "yearly_data"):
        candidate = result.get(key)
        if isinstance(candidate, list) and candidate and isinstance(candidate[0], dict):
            rows = candidate[:12]
            break
    if not rows:
        return None
    columns = list(dict.fromkeys(
        key for row in rows for key in row.keys()
        if not isinstance(row.get(key), (dict, list))
    ))[:8]
    if not columns:
        return None
    header = "".join(f"<th>{escape(str(column))}</th>" for column in columns)
    body = "".join(
        "<tr>" + "".join(
            f"<td>{escape(str(row.get(column, '')))}</td>" for column in columns
        ) + "</tr>" for row in rows
    )
    raw_claims = ""
    for row in rows:
        claims = row.get("raw_claims") or row.get("claims") or []
        if claims:
            raw_claims += "<details><summary>" + escape(str(row.get("patent_number", ""))) + " · " + escape(str(row.get("claims_structure_status", "unknown"))) + " · " + escape(str(row.get("claims_source", "unknown"))) + "</summary>"
            for claim in claims:
                if not isinstance(claim, dict):
                    continue
                number = claim.get("claim_number", claim.get("number"))
                label = f"权利要求 {number} · " if number is not None else ""
                raw_claims += "<p>" + escape(label + str(claim.get("language", "und"))) + " · " + escape(str(claim.get("text", ""))) + "</p>"
                for element in claim.get("elements") or []:
                    if isinstance(element, dict):
                        raw_claims += "<p>" + escape(f"要素 {element.get('element_number', '')} · {element.get('text', '')}") + "</p>"
            raw_claims += "</details>"
    return (
        raw_claims + '<div class="structured-preview"><table><thead><tr>' + header +
        "</tr></thead><tbody>" + body + "</tbody></table></div>"
    )


@router.post("/report/export")
async def report_export(req: ExportRequest, container: AppContainer = Depends(get_container)):
    service = container.report_service or ReportService(ReportGenerator)
    container.report_service = service
    html = service.export_html(req.title, req.messages)
    report_id = ""
    if container.conversation_store is not None:
        try:
            report_id = await container.conversation_store.save_report(
                req.title, html, req.session_id, req.turn_id,
            )
        except Exception as exc:
            raise HTTPException(422, f"报告记录保存失败: {type(exc).__name__}") from exc
    return HTMLResponse(content=html, headers={"X-Report-ID": report_id} if report_id else None)


def _repo(container: AppContainer):
    if container.conversation_store is None:
        raise HTTPException(503, "会话存储尚未初始化")
    return container.conversation_store


@router.get("/sessions/{session_id}/report-turns")
async def list_report_turns(session_id: str, container: AppContainer = Depends(get_container)):
    try:
        return {"turns": await _repo(container).list_report_turns(session_id)}
    except KeyError as exc:
        raise HTTPException(404, "会话不存在") from exc


@router.post("/reports")
async def create_report(
    req: CreateReportRequest, container: AppContainer = Depends(get_container),
):
    repo = _repo(container)
    try:
        detail = await repo.report_detail(req.session_id, req.turn_id)
    except KeyError as exc:
        raise HTTPException(404, "会话不存在") from exc
    selected_turns = detail["turns"]
    if req.turn_id and not selected_turns:
        raise HTTPException(404, "会话中不存在指定轮次")
    executions_by_turn = {}
    for execution in detail.get("tool_executions", []):
        executions_by_turn.setdefault(execution.get("turn_id"), []).append(execution)

    def source_version(execution, turn_version):
        return ((execution.get("provenance") or {}).get("dataset_version_id")
                or ((execution.get("result") or {}).get("provenance") or {}).get("dataset_version_id")
                or turn_version)

    version_ids = {}
    for turn in selected_turns:
        turn_version = turn.get("dataset_version_id")
        if turn_version or not executions_by_turn.get(turn["id"]):
            version_ids[turn_version] = None
        for execution in executions_by_turn.get(turn["id"], []):
            version_ids[source_version(execution, turn_version)] = None

    if not selected_turns:
        version_ids[detail["session"].get("dataset_version_id")] = None
    versions = await repo.report_versions(version_ids)
    html = await asyncio.to_thread(
        _render_report, req, selected_turns, executions_by_turn, source_version, version_ids, versions,
    )
    report_id = await repo.save_report(req.title, html, req.session_id, req.turn_id)
    return {
        "report": {
            "id": report_id, "session_id": req.session_id,
            "turn_id": req.turn_id, "title": req.title, "format": "html",
            "download_url": f"/api/reports/{report_id}",
        }
    }


def _render_report(req, selected_turns, executions_by_turn, source_version, version_ids, versions):
    generator = ReportGenerator()
    dataset_meta = [f"会话 ID: {req.session_id}"]
    licenses = {}
    for version_id in version_ids:
        version = versions.get(version_id)
        dataset_meta.append(f"数据版本: {version_id or '未记录'}")
        if version:
            dataset_meta.extend([
                f"数据集: {version.get('name', '')}",
                f"记录数: {version.get('record_count', 0)}",
                f"数据适配器: {version.get('adapter', 'unknown')}",
                f"内容哈希: {version.get('content_hash', '')}",
            ])
            source = version.get("import_report") or {}
            dataset_meta.append("来源/许可/缺口: " + json.dumps(source, ensure_ascii=False))
            licenses[version_id] = json.dumps({
                key: source[key] for key in ("license", "license_note", "source_formats")
                if key in source
            }, ensure_ascii=False)
    generator.add_section("报告与数据范围", "\n".join(dataset_meta))
    for turn in selected_turns:
        generator.add_section("分析轮次", f"轮次 ID: {turn['id']}\n数据版本: {turn.get('dataset_version_id') or '未记录'}")
        if turn.get("user_message"):
            generator.add_section("用户问题", turn["user_message"])
        if turn.get("final_text"):
            generator.add_section("Agent 综合结论", turn["final_text"])
        for execution in executions_by_turn.get(turn["id"], []):
            version_id = source_version(execution, turn.get("dataset_version_id"))
            result = execution.get("result") or {}
            lines = [
                f"数据版本: {version_id or '未记录'}",
                f"状态: {execution.get('status', '')}",
                f"参数: {execution.get('parameters', {})}",
                f"耗时: {execution.get('duration_ms', 0)} ms",
            ]
            metadata=result.get("result_metadata") or {}
            for key in ("date_basis","count_unit","missing_date_records","missing_identity_records","evidence_selector_version","evidence_bins","field_status"):
                if key in metadata:lines.append(f"{key}: {json.dumps(metadata[key],ensure_ascii=False)}")
            algorithm=result.get("algorithm_execution") or {}
            if algorithm:lines.append("算法与版本: "+json.dumps(algorithm,ensure_ascii=False))
            lines.append("执行证据: "+str(execution.get("id","")))
            if version_id in licenses:
                lines.append("来源及许可（详见本版本数据范围）: " + licenses[version_id])
            if result.get("summary"):
                lines.append(f"摘要: {result['summary']}")
            if result.get("methodology"):
                lines.append(f"方法: {result['methodology']}")
            warnings = result.get("warnings") or []
            if warnings:
                lines.append("警告: " + "；".join(str(item) for item in warnings))
            provenance = execution.get("provenance") or result.get("provenance") or {}
            if provenance:
                lines.append(f"证据追踪: {provenance}")
            generator.add_section(
                f"工具证据 · {execution.get('tool_name', 'unknown')}",
                "\n".join(lines),
                _structured_preview(result),
            )
    return generator.generate_html(req.title)


@router.get("/reports")
async def list_reports(container: AppContainer = Depends(get_container)):
    return {"reports": await _repo(container).list_reports()}


@router.get("/reports/{report_id}")
async def get_report(report_id: str, container: AppContainer = Depends(get_container)):
    report = await _repo(container).get_report(report_id)
    if not report:
        raise HTTPException(404, "报告不存在")
    return HTMLResponse(
        content=report["content_text"],
        headers={"Content-Disposition": f'inline; filename="{report_id}.html"'},
    )
