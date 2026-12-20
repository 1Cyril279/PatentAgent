"""Local management API. Require a non-simple header and reject foreign origins."""

import asyncio
import json
import os
import subprocess
import sys
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field, SecretStr

from patent_agent.application.data_sources import catalog, connectors
from patent_agent.application.data_sources.contracts import Job, Source, Strict
from patent_agent.application.data_sources.hub import Hub, now


def access(request: Request):
    origin = request.headers.get("origin")
    if request.headers.get("x-patent-hub") != "1" or (
        origin
        and origin not in request.app.state.container.settings.cors_origins
        and origin != f"{request.url.scheme}://{request.headers.get('host')}"
    ):
        raise HTTPException(403, "local_access_required")
    return request.app.state.source_hub


HubDep = Annotated[Hub, Depends(access)]
router = APIRouter(
    prefix="/api/v1", tags=["data-sources"], dependencies=[Depends(access)]
)


class Save(Strict):
    config: Source
    rev: int = 0
    id: str = ""


class Confirm(Strict):
    preview_id: str


class MappingTest(Strict):
    config: Source
    sample: dict | list
    query: str = ""


@router.post("/preview-mapping")
def preview_mapping(body: MappingTest):
    try:
        # Only apply the declared mapping to an inline sample. No outbound calls.
        job = Job(
            name="preview",
            operation="detail" if body.config.operation == "detail" else "search",
            query=body.query or "sample",
            region="",
            sources=["preview"],
        )
        rows, cursor = connectors.mapped(body.sample, body.config, job)
        return {
            "total": len(rows),
            "has_next": bool(cursor),
            "items": [
                {
                    "publication": r.patent_number,
                    "title": r.title,
                    "missing": [
                        f
                        for f in ("title", "abstract", "publication_date")
                        if not getattr(r, f)
                    ],
                }
                for r in rows[:5]
            ],
        }
    except (ValueError, TypeError, KeyError, connectors.Failure):
        raise HTTPException(
            422, "请核对记录路径、字段映射和公开号。详情样本需填写对应的公开号。"
        ) from None


class Credential(Strict):
    rev: int
    token: SecretStr = Field(min_length=1, max_length=8192)


@router.put("/sources/{key}/credential")
def credential(key: str, body: Credential, h: HubDep):
    if key.startswith("local_"):
        raise HTTPException(409, "内置本地数据不需要密钥")
    try:
        h.credential(key, body.rev, body.token.get_secret_value())
    except Exception:  # noqa: BLE001 - never return credential provider errors
        raise HTTPException(
            409, "保存失败，请核对版本或使用 Windows DPAPI 和 pywin32"
        ) from None
    return {"configured": True}


class Action(Strict):
    action: str
    rev: int = 0


@router.get("/hub")
def dashboard(h: HubDep):
    try:
        available = list(catalog.catalog().values())
        error = ""
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        available = []
        error = "可信目录校验失败"
    with h.tx(write=False) as db:

        def rows(sql):
            return [dict(row) for row in db.execute(sql)]

        sources = rows(
            "SELECT *,EXISTS(SELECT 1 FROM hub_secrets WHERE source=hub_sources.id) AS secured FROM hub_sources ORDER BY rowid"
        )
        for s in sources:
            s["config"] = json.loads(s["config"])
            s["history"] = [
                v[0]
                for v in db.execute(
                    "SELECT rev FROM hub_versions WHERE source=? ORDER BY rev DESC LIMIT 10",
                    (s["id"],),
                )
            ]
        runs = rows("""SELECT id,state,ts,reason,version,dataset,plan,spec,
            (SELECT COALESCE(SUM(qty),0) FROM hub_pages WHERE run=hub_runs.id) AS qty,
            (SELECT COALESCE(SUM(amount),0) FROM hub_calls WHERE run=hub_runs.id) AS spent
            FROM hub_runs ORDER BY rowid DESC LIMIT 100""")
        plans = rows("SELECT * FROM hub_plans")
        for r in runs + plans:
            spec = json.loads(r.pop("spec"))
            r["name"] = spec["job"]["name"]
            r["probe"] = spec["probe"]
        return {
            "sources": sources,
            "runs": runs,
            "plans": plans,
            "catalog": available,
            "catalog_error": error,
            "installed": rows("SELECT * FROM hub_releases"),
            "mode": rows("SELECT * FROM hub_mode")[0],
            "calls": rows("SELECT * FROM hub_calls ORDER BY rowid DESC LIMIT 100"),
            "events": rows("SELECT * FROM hub_events ORDER BY id DESC LIMIT 100"),
        }


@router.post("/sources")
def save(body: Save, h: HubDep):
    try:
        return {"id": h.save(body.config, body.id, body.rev)}
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/sources/{key}/actions")
def action(key: str, body: Action, h: HubDep):
    with h.tx() as db:
        if body.action not in ("enable", "disable", "archive"):
            raise HTTPException(422, "invalid_action")
        if body.action == "archive":
            if (
                key.startswith("local_")
                or db.execute(
                    """SELECT 1 FROM hub_plans WHERE enabled AND instr(spec,?)>0 UNION ALL
                SELECT 1 FROM hub_runs WHERE state NOT IN ('completed','cancelled') AND instr(spec,?)>0""",
                    (key, key),
                ).fetchone()
            ):
                raise HTTPException(409, "来源仍被引用或为内置数据集")
            result = db.execute(
                "DELETE FROM hub_sources WHERE id=? AND rev=?", (key, body.rev)
            )
            db.execute("DELETE FROM hub_secrets WHERE source=?", (key,))
        else:
            enabled = body.action == "enable"
            result = db.execute(
                "UPDATE hub_sources SET enabled=? WHERE id=? AND rev=? AND (verified OR NOT ?)",
                (enabled, key, body.rev, enabled),
            )
        if not result.rowcount:
            raise HTTPException(409, "请先用有效样本测试当前版本")
        h.event(db, body.action, key)
    return {"ok": True}


@router.post("/sources/{key}/rollback/{version}")
def rollback(key: str, version: int, body: Action, h: HubDep):
    with h.tx(write=False) as db:
        row = db.execute(
            "SELECT config FROM hub_versions WHERE source=? AND rev=?", (key, version)
        ).fetchone()
    if not row:
        raise HTTPException(404, "未知版本")
    try:
        h.save(Source.model_validate_json(row[0]), key, body.rev)
    except ValueError:
        raise HTTPException(409, "版本冲突") from None
    return {"ok": True}


@router.post("/sources/{key}/tools")
async def discover(key: str, h: HubDep):
    with h.tx(write=False) as db:
        row = db.execute(
            "SELECT config,rev FROM hub_sources WHERE id=?", (key,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "unknown_source")
        s = Source.model_validate_json(row[0])
        image = db.execute(
            "SELECT image FROM hub_releases WHERE id=?", (s.endpoint,)
        ).fetchone()
    if s.kind not in ("mcp", "local_mcp"):
        raise HTTPException(422, "not_mcp")
    marker = connectors._acquisition_logging.set(True)
    try:
        async with asyncio.timeout(30):
            h.bind_secret(s, key, row["rev"])
            return await connectors.remote(s, {}, image[0] if image else "", True)
    except Exception:  # noqa: BLE001 - SDK exception groups may include remote credentials
        raise HTTPException(409, "无法获取工具，请检查 MCP SDK、端点与认证") from None
    finally:
        connectors._acquisition_logging.reset(marker)


@router.post("/previews")
def preview(job: Job, h: HubDep, probe: bool = False):
    try:
        return h.preview(job, probe)
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.post("/runs", status_code=202)
def confirm(body: Confirm, h: HubDep):
    try:
        return {"run_id": h.confirm(body.preview_id)}
    except ValueError as e:
        raise HTTPException(409, str(e)) from None


@router.get("/runs/{key}/records")
def records(key: str, h: HubDep, offset: int = 0):
    try:
        data = h.records(key)
        return {"total": len(data), "items": data[max(0, offset) : max(0, offset) + 20]}
    except ValueError:
        raise HTTPException(404, "unknown_run") from None


@router.get("/runs/{key}/report")
def report(key: str, h: HubDep):
    try:
        return h.report(key)
    except ValueError:
        raise HTTPException(404, "unknown_run") from None


@router.post("/runs/{key}/actions")
async def control(key: str, body: Action, h: HubDep):
    if body.action == "publish":
        try:
            return {"version": await h.publish(key)}
        except (ValueError, OSError, RuntimeError):
            raise HTTPException(409, "无法发布，请检查任务完整性和数据目录") from None
    transitions = {
        "resume": (("paused", "blocked"), "queued"),
        "cancel": (("paused", "blocked", "running", "queued", "partial"), "cancelled"),
        "pause": (("queued", "running"), "paused"),
    }
    with h.tx() as db:
        row = db.execute("SELECT * FROM hub_runs WHERE id=?", (key,)).fetchone()
        if (
            not row
            or body.action not in transitions
            or row["state"] not in transitions[body.action][0]
        ):
            raise HTTPException(409, "invalid_transition")
        if (
            body.action == "resume"
            and db.execute(
                "SELECT 1 FROM hub_calls WHERE run=? AND status IN ('unknown','reserved') AND amount>0",
                (key,),
            ).fetchone()
        ):
            raise HTTPException(409, "请先核对未决费用")
        db.execute(
            "UPDATE hub_runs SET state=?,owner='',reason='',due=? WHERE id=?",
            (transitions[body.action][1], now(), key),
        )
        h.event(db, body.action, key)
    return {"ok": True}


@router.post("/plans/{key}/actions")
def toggle(key: str, body: Action, h: HubDep):
    with h.tx() as db:
        if (
            body.action not in ("pause", "resume")
            or not db.execute(
                "UPDATE hub_plans SET enabled=? WHERE id=?",
                (body.action == "resume", key),
            ).rowcount
        ):
            raise HTTPException(409, "invalid_plan")
        h.event(db, body.action, key)
    return {"ok": True}


@router.post("/calls/{key}/actions")
def reconcile(key: str, body: Action, h: HubDep):
    with h.tx() as db:
        if (
            body.action not in ("charged", "released")
            or not db.execute(
                """UPDATE hub_calls SET status=?,amount=CASE WHEN ? THEN amount ELSE 0 END
                   WHERE id=? AND (status='unknown' OR (status='reserved' AND ts<?))""",
                (body.action, body.action == "charged", key, now() - 120),
            ).rowcount
        ):
            raise HTTPException(409, "不可重复核账")
        h.event(db, body.action, key)
    return {"ok": True}


@router.post("/mcp/releases/{key}")
async def install(key: str, h: HubDep):
    try:
        image = await catalog.install(key)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        ImportError,
        OSError,
        TimeoutError,
    ):
        raise HTTPException(
            409, "安装失败，请检查可信目录、Docker 和镜像摘要"
        ) from None
    with h.tx() as db:
        prior = db.execute(
            "SELECT image FROM hub_releases WHERE id=?", (key,)
        ).fetchone()
        if prior and prior[0] != image:
            raise HTTPException(409, "新版本需要独立目录标识")
        db.execute("INSERT OR IGNORE INTO hub_releases VALUES(?,?)", (key, image))
        h.event(db, "install", key)
    return {"ok": True}


@router.put("/scheduler")
async def scheduler(mode: Literal["embedded", "service"], h: HubDep):
    service = mode == "service"
    with h.tx() as db:
        if (
            service
            and db.execute(
                "SELECT 1 FROM hub_mode WHERE service AND heartbeat>?", (now() - 150,)
            ).fetchone()
        ):
            return {"ok": True}
        db.execute("UPDATE hub_mode SET service=?,heartbeat=0", (service,))
        h.event(db, "mode", mode)
    if service:
        try:
            options = (
                {"creationflags": subprocess.CREATE_NO_WINDOW}
                if os.name == "nt"
                else {"start_new_session": True}
            )
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "patent_agent.application.data_sources.worker",
                cwd=str(h.container.settings.project_root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={**os.environ, "PATENTAGENT_SESSION_DB": str(h.path)},
                **options,
            )
            for _ in range(120):
                await asyncio.sleep(0.25)
                with h.tx(write=False) as db:
                    if db.execute("SELECT heartbeat FROM hub_mode").fetchone()[0]:
                        return {"ok": True}
                if proc.returncode is not None:
                    break
        except OSError:
            pass
        with h.tx() as db:
            db.execute("UPDATE hub_mode SET service=0")
        raise HTTPException(409, "后台进程未就绪，已恢复工作台模式")
    return {"ok": True}
