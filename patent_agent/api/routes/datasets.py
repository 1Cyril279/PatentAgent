"""Dataset import, quality summary and version routes."""

from __future__ import annotations

import asyncio
import re
import shutil
import threading
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile

from patent_agent.api.dependencies import get_container, resolve_dataset
from patent_agent.api.schemas import DatasetUpdateRequest, LoadRequest
from patent_agent.application import DatasetCatalog, DatasetImportService
from patent_agent.infrastructure import AppContainer
from patent_agent.infrastructure.observability import current_trace_id
from patent_agent.security import dataset_inventory, validate_input_dir
from storage.dataset_manifest import inspect_dii_batches


router = APIRouter(prefix="/api", tags=["datasets"])

_ALLOWED_EXTENSIONS = {".txt", ".jsonl", ".ndjson", ".json", ".xml"}
_SOURCE_FORMATS = {
    "auto", "wos_dii", "google_patents_jsonl", "uspto_grant_xml",
    "uspto_file_wrapper_json", "canonical_jsonl",
}
_SAFE_DATASET_ID = re.compile(r"^dataset_[A-Za-z0-9_-]{6,80}$")


def _repo(container: AppContainer):
    if container.conversation_store is None:
        raise HTTPException(503, "会话存储尚未初始化")
    return container.conversation_store


@router.post("/data/load")
async def data_load(req: LoadRequest, container: AppContainer = Depends(get_container)):
    try:
        input_dir = validate_input_dir(req.input_dir, container.settings.data_root)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    service = container.dataset_service or DatasetImportService()
    container.dataset_service = service
    try:
        store = await asyncio.to_thread(service.load, input_dir, req.source_format)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    store._load_diagnostics = await asyncio.to_thread(
        inspect_dii_batches, input_dir, store.record_count,
    )
    summary = await asyncio.to_thread(DatasetCatalog().summary, store)
    await _repo(container).upsert_dataset_snapshot(
        {
            **summary["dataset_snapshot"],
            "storage_path": input_dir,
            "source_root": input_dir,
        },
    )
    container.store = store
    if container.dataset_runtime:
        container.dataset_runtime.register(store, summary["dataset_snapshot"]["version_id"])
    return {
        **summary,
        "datasets": dataset_inventory(container.settings.data_root),
        "trace_id": current_trace_id(),
    }


def dataset_summary_payload(container: AppContainer, dataset):
    if dataset is None or (dataset.is_empty and not dataset._import_report.get("application_evidence")):
        raise HTTPException(404, "No patent data loaded or session is unbound.")
    return {
        **DatasetCatalog().summary(dataset),
        "datasets": dataset_inventory(container.settings.data_root),
        "trace_id": current_trace_id(),
    }


@router.get("/data/summary")
async def data_summary(container: AppContainer = Depends(get_container), session_id: str | None = None):
    return await asyncio.to_thread(dataset_summary_payload, container, await resolve_dataset(container, session_id))


@router.get("/datasets")
async def list_datasets(container: AppContainer = Depends(get_container), *, compact: bool = False):
    if compact:
        return {"datasets": await _repo(container).list_dataset_summaries(), "trace_id": current_trace_id()}
    versions = await _repo(container).list_dataset_versions()
    grouped: dict[str, dict] = {}
    for version in versions:
        dataset = grouped.setdefault(version["dataset_id"], {
            "id": version["dataset_id"],
            "name": version.get("name") or version["dataset_id"],
            "source_root": version.get("source_root", ""),
            "latest_version": version,
            "version_count": 0,
            "status": version.get("dataset_status", "ready"),
        })
        dataset["version_count"] += 1
    return {"datasets": list(grouped.values()), "trace_id": current_trace_id()}


@router.get("/datasets/{dataset_id}/versions")
async def list_dataset_versions(dataset_id: str, container: AppContainer = Depends(get_container)):
    versions = await _repo(container).list_dataset_versions(dataset_id)
    if not versions:
        raise HTTPException(404, "数据集不存在")
    return {"dataset_id": dataset_id, "versions": versions, "trace_id": current_trace_id()}


@router.patch("/datasets/{dataset_id}")
async def update_dataset(
    dataset_id: str, req: DatasetUpdateRequest,
    container: AppContainer = Depends(get_container),
):
    try:
        dataset = await _repo(container).update_dataset(
            dataset_id, **req.model_dump(exclude_none=True),
        )
    except KeyError as exc:
        raise HTTPException(404, "数据集不存在") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"dataset": dataset, "trace_id": current_trace_id()}


@router.post("/datasets/imports", status_code=202)
async def upload_dataset(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    name: str = Form("新数据集"),
    source_format: str = Form("auto"),
    dataset_id: str = Form(""),
    container: AppContainer = Depends(get_container),
):
    if not files:
        raise HTTPException(422, "请至少选择一个文件")
    if source_format not in _SOURCE_FORMATS:
        raise HTTPException(422, "不支持的数据源格式")
    if dataset_id and not _SAFE_DATASET_ID.fullmatch(dataset_id):
        raise HTTPException(422, "dataset_id 格式无效")
    import_id = f"import_{uuid4().hex}"
    selected_dataset_id = dataset_id or f"dataset_{uuid4().hex}"
    stage_root = (
        container.settings.data_root / ".patentagent" / "uploads" / import_id
    ).resolve()
    source_root = stage_root / "source"
    source_root.mkdir(parents=True, exist_ok=False)
    total = 0
    staged_names: list[str] = []
    try:
        for upload in files:
            filename = Path(upload.filename or "").name
            if not filename or filename != upload.filename:
                raise ValueError("文件名包含非法路径")
            if Path(filename).suffix.lower() not in _ALLOWED_EXTENSIONS:
                raise ValueError(f"不支持的文件扩展名: {filename}")
            target = source_root / filename
            if target.exists():
                raise ValueError(f"文件名重复: {filename}")
            file_size = 0
            with target.open("xb") as handle:
                while chunk := await upload.read(1024 * 1024):
                    file_size += len(chunk)
                    total += len(chunk)
                    if file_size > container.settings.max_upload_file_bytes:
                        raise ValueError(f"文件超过单文件大小限制: {filename}")
                    if total > container.settings.max_upload_total_bytes:
                        raise ValueError("上传文件总量超过限制")
                    handle.write(chunk)
            staged_names.append(filename)
    except (OSError, ValueError) as exc:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise HTTPException(422, str(exc)) from exc
    finally:
        for upload in files:
            await upload.close()

    repo = _repo(container)
    await repo.create_import(import_id, str(source_root), {
        "dataset_id": selected_dataset_id,
        "name": name.strip() or "新数据集",
        "source_format": source_format,
        "files": staged_names,
        "bytes_received": total,
        "progress": 0,
    })
    background_tasks.add_task(
        _process_upload, container, import_id, selected_dataset_id,
        name.strip() or "新数据集", source_format, stage_root, source_root,
    )
    return {
        "import_id": import_id, "status": "queued",
        "dataset_id": selected_dataset_id, "files": staged_names,
        "trace_id": current_trace_id(),
    }


@router.get("/imports/{import_id}")
async def get_import(import_id: str, container: AppContainer = Depends(get_container)):
    record = await _repo(container).get_import(import_id)
    if not record:
        raise HTTPException(404, "导入任务不存在")
    return {"import": record, "trace_id": current_trace_id()}


async def _process_upload(
    container: AppContainer, import_id: str, dataset_id: str, name: str,
    source_format: str, stage_root: Path, source_root: Path,
) -> None:
    repo = _repo(container)
    try:
        current = await repo.get_import(import_id) or {}
        metrics = dict(current.get("metrics") or {})
        metrics.update({"progress": 20, "stage": "parsing"})
        await repo.update_import(import_id, status="parsing", metrics_json=metrics)
        service = container.dataset_service or DatasetImportService()
        container.dataset_service = service
        loader = service.load_columnar if metrics.get("bytes_received", 0) > 32 * 2**20 else service.load
        store = await asyncio.to_thread(loader, str(source_root), source_format)
        if store.is_empty and not store._import_report.get("application_evidence"):
            report = store.audit().get("import_report", {})
            issues = report.get("issues", [])
            detail = issues[0].get("message") if issues else "没有解析出专利记录"
            raise ValueError(detail)
        from patent_agent.application.dataset_publication import publish_dataset
        await publish_dataset(container, store, source_root, dataset_id, name, import_id)
        shutil.rmtree(stage_root, ignore_errors=True)
    except Exception as exc:
        shutil.rmtree(stage_root, ignore_errors=True)
        try:
            if (await repo.get_import(import_id) or {}).get("status") == "completed":
                return
            await repo.update_import(
                import_id, status="failed", error_category="import_failed",
                error=str(exc)[:500], metrics_json={"progress": 100, "stage": "failed"},
            )
        except Exception:
            pass


@router.post("/datasets/directory-imports", status_code=202)
async def import_directory(req: LoadRequest, background_tasks: BackgroundTasks,
                           container: AppContainer = Depends(get_container)):
    root = container.settings.data_root.resolve()
    try:
        path = Path(validate_input_dir(req.input_dir, root))
        if not path.is_dir() or any(part.startswith(".") for part in path.relative_to(root).parts):
            raise ValueError("请选择允许目录下的原始专利数据目录")
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from exc
    if len(container.directory_jobs) >= 4:
        raise HTTPException(429, "导入队列已满，请稍后重试")
    ident = f"import_{uuid4().hex}"
    dataset_id = f"dataset_{uuid4().hex}"
    stage = root / ".patentagent" / "uploads" / ident
    if stage.resolve() != stage:
        raise HTTPException(403, "临时目录路径无效")
    cancel = threading.Event()
    container.directory_jobs[ident] = cancel
    try:
        await _repo(container).create_import(ident, str(stage / "source"), {
            "dataset_id": dataset_id, "source_format": req.source_format,
            "name": path.name, "stage": "queued", "progress": 0,
        })
    except BaseException:
        container.directory_jobs.pop(ident, None)
        raise
    background_tasks.add_task(_directory_worker, container, path, stage, ident,
                              dataset_id, req.source_format, cancel)
    return {"import_id": ident, "dataset_id": dataset_id, "status": "queued",
            "trace_id": current_trace_id()}


@router.post("/imports/{import_id}/cancel")
async def cancel_import(import_id: str, container: AppContainer = Depends(get_container)):
    flag = container.directory_jobs.get(import_id)
    if flag is None:
        raise HTTPException(409, "没有可取消的目录导入任务")
    flag.set()
    return {"import_id": import_id, "status": "cancelling"}


def _stage_directory(path, source, check):
    from engine.adapters.importer import PatentDatasetImporter
    check()
    source.mkdir(parents=True, exist_ok=False)
    if (path / "patentagent-import.json").is_symlink():
        raise ValueError("导入清单不能是符号链接")
    manifest = PatentDatasetImporter._load_manifest(path)
    # _file_specs resolves paths and skips missing entries for legacy imports.
    # A managed directory must be complete and portable before it is copied.
    if manifest:
        for item in manifest.files:
            check()
            rel = Path(item.path)
            candidate = path / rel
            if (rel.is_absolute() or any(part.startswith(".") for part in rel.parts)
                    or candidate.resolve() != candidate):
                raise ValueError("导入清单包含不安全的来源路径")
            if rel.suffix.lower() not in _ALLOWED_EXTENSIONS:
                raise ValueError("导入清单包含不支持的文件类型")
            if not candidate.is_file():
                raise ValueError("导入清单所列文件缺失")
    paths = [item[0] for item in PatentDatasetImporter()._file_specs(path, manifest, "auto")]
    paths.extend(path / name for name in ("patentagent-import.json", "manifest.json")
                 if (path / name).is_file())
    inputs = []
    required = 0
    for src in dict.fromkeys(paths):
        check()
        if src.suffix.lower() not in _ALLOWED_EXTENSIONS:
            continue
        rel = src.relative_to(path)
        if src.resolve() != src or any(part.startswith(".") for part in rel.parts):
            raise ValueError("目录包含不安全的来源路径")
        required += src.stat().st_size
        inputs.append((src, rel))
    if shutil.disk_usage(source).free < required:
        raise ValueError("磁盘空间不足，无法暂存导入目录")
    for src, rel in inputs:
        check()
        dest = source / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as reader, dest.open("xb") as writer:
            while block := reader.read(1024 * 1024):
                check()
                writer.write(block)


async def _directory_worker(container, path, stage, ident, dataset_id, source_format, cancel):
    from patent_agent.application.dataset_publication import publish_dataset
    repo = _repo(container)
    source = stage / "source"

    def check():
        if cancel.is_set():
            raise InterruptedError("已取消目录导入")

    async def run_stage(func, *args):
        # Cancelling the awaiter cannot stop an active filesystem thread.
        worker = asyncio.create_task(asyncio.to_thread(func, *args))
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel.set()
            while not worker.done():
                try:
                    await asyncio.wait({worker})
                except asyncio.CancelledError:
                    continue
            if not worker.cancelled():
                worker.exception()  # Consume cooperative InterruptedError before propagating cancellation.
            raise

    async def progress(step, percentage):
        job = await repo.get_import(ident)
        await repo.update_import(ident, status="parsing",
                                 metrics_json={**job["metrics"], "stage": step, "progress": percentage})

    try:
        async with container.directory_slot:
            check()
            await progress("copying", 5)
            await run_stage(_stage_directory, path, source, check)
            await progress("parsing", 20)
            service = container.dataset_service or DatasetImportService()
            store = await run_stage(service.load_columnar, str(source), source_format, check)
            if store.is_empty and not store._import_report.get("application_evidence"):
                raise ValueError("没有可发布的记录，请检查数据格式")
            await progress("verifying", 85)
            await run_stage(store.snapshot)
            check()
            container.directory_jobs.pop(ident, None)
            await publish_dataset(container, store, source, dataset_id, path.name, ident)
    except asyncio.CancelledError:
        # Once publication starts, leave its commit outcome to the publication service.
        if ident in container.directory_jobs:
            cancel.set()
            await repo.update_import(ident, status="failed", error="已取消目录导入",
                                     error_category="cancelled",
                                     metrics_json={"dataset_id": dataset_id, "stage": "failed", "progress": 100})
        raise
    except Exception as exc:
        if (await repo.get_import(ident))["status"] != "completed":
            await repo.update_import(ident, status="failed", error=str(exc)[:500],
                                     error_category="cancelled" if cancel.is_set() else "import_failed",
                                     metrics_json={"dataset_id": dataset_id, "stage": "failed", "progress": 100})
    finally:
        container.directory_jobs.pop(ident, None)
        await asyncio.to_thread(shutil.rmtree, stage, True)
