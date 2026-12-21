import asyncio
from pathlib import Path
import shutil
import threading

from fastapi import BackgroundTasks, HTTPException
import pandas as pd
import pytest

from patent_agent.api.routes.datasets import import_directory, cancel_import
from patent_agent.api.schemas import LoadRequest
from patent_agent.application.dataset_runtime import DatasetRuntimeManager
from patent_agent.application.services import DatasetImportService
from storage.columnar import ParquetStore
from tests.test_acquisitions import container
from tools.runtime import run_cpu, checkpoint, ResourceLimitError


def sample(path):
    shutil.copytree(Path(__file__).parent / "fixtures" / "official_formats", path)
    return path


@pytest.mark.parametrize("batch_size", [1, 2, 8192])
def test_staged_identity_and_projection(tmp_path, batch_size):
    root = sample(tmp_path / "sample")
    service = DatasetImportService()
    original = service.load(str(root))
    disk = service.load_columnar(str(root), batch_size=batch_size)
    assert original.snapshot() == disk.snapshot()
    assert all(disk._import_report[k] == v for k, v in original._import_report.items())
    pd.testing.assert_frame_equal(original.get_all(), disk.get_all())
    pd.testing.assert_frame_equal(original.take_rows([2, 1, 2]), disk.take_rows([2, 1, 2]))
    for scope in [{"text_query": "carbon"}, {"family_deduplication": "simple"}, {"year_start": 1900}]:
        a, b = (store.filtered_by_scope(scope) for store in (original, disk))
        assert a.snapshot() == b.snapshot()
        pd.testing.assert_frame_equal(a.get_all(), b.get_all())
    disk._part(0).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="requires_reimport"):
        ParquetStore.open(root, disk._import_report)


@pytest.mark.asyncio
async def test_directory_import_cancellation_reload_and_integrity(tmp_path):
    app = await container(tmp_path)
    root = sample(app.settings.data_root / "sample")
    request = LoadRequest(input_dir=str(root))
    tasks = BackgroundTasks()
    job = await import_directory(request, tasks, app)
    await cancel_import(job["import_id"], app)
    await tasks()
    assert (await app.conversation_store.get_import(job["import_id"]))["error_category"] == "cancelled"
    assert not await app.conversation_store.list_dataset_versions()
    tasks = BackgroundTasks()
    job = await import_directory(request, tasks, app)
    await tasks()
    state = await app.conversation_store.get_import(job["import_id"])
    assert state["status"] == "completed", state
    assert not (root / ".pa-columns").exists()
    key = state["dataset_version_id"]
    runtime = DatasetRuntimeManager(app.conversation_store, app.dataset_service)
    stores = await asyncio.gather(*(runtime.get(key) for _ in range(4)))
    assert all(item is stores[0] for item in stores) and stores[0].disk_backed
    assert stores[0].snapshot() == app.store.snapshot()
    assert stores[0].get_all().equals(app.store.get_all())
    (Path(app.store._source_dir) / "google_patents_sample.jsonl").write_text("{}")
    with pytest.raises(ValueError, match="requires_reimport"):
        await DatasetRuntimeManager(app.conversation_store, app.dataset_service).get(key)
    with pytest.raises(HTTPException):
        await import_directory(LoadRequest(input_dir=str(tmp_path)), BackgroundTasks(), app)


@pytest.mark.asyncio
async def test_cancelled_worker_retains_reservation(monkeypatch):
    import tools.runtime as runtime
    monkeypatch.setattr(runtime, "_slots", threading.BoundedSemaphore(1))
    ready, release, stopped = (threading.Event() for _ in range(3))

    def work():
        ready.set()
        release.wait(5)
        try:
            checkpoint()
        finally:
            stopped.set()

    task = asyncio.create_task(run_cpu(work))
    assert await asyncio.to_thread(ready.wait, 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    try:
        with pytest.raises(ResourceLimitError):
            await run_cpu(lambda: None)
    finally:
        release.set()
    assert await asyncio.to_thread(stopped.wait, 2)



@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "escape", "symlink", "extension", "space", "checksum"])
async def test_managed_directory_rejects_partial_inputs(tmp_path, monkeypatch, failure):
    import json
    from types import SimpleNamespace

    app = await container(tmp_path)
    root = sample(app.settings.data_root / "sample")
    manifest = root / "patentagent-import.json"
    data = json.loads(manifest.read_text())
    item = data["files"][-1]
    if failure == "space":
        monkeypatch.setattr(shutil, "disk_usage", lambda path: SimpleNamespace(free=0))
    elif failure == "checksum":
        item["sha256"] = "0" * 64
    else:
        target = root / item["path"]
        if failure == "symlink":
            try:
                (root / "alias.json").symlink_to(target)
            except OSError:
                pytest.skip("symlinks unavailable")
            item["path"] = "alias.json"
        elif failure == "extension":
            item["path"] = "wrong.bin"
            shutil.copyfile(target, root / item["path"])
        elif failure == "escape":
            item["path"] = "../outside.json"
        else:
            item["path"] = "missing.json"
    manifest.write_text(json.dumps(data))
    tasks = BackgroundTasks()
    job = await import_directory(LoadRequest(input_dir=str(root)), tasks, app)
    await tasks()
    state = await app.conversation_store.get_import(job["import_id"])
    assert state["status"] == "failed"
    assert not await app.conversation_store.list_dataset_versions()
    assert manifest.is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["_prepare", "_finish"])
async def test_read_deadline_includes_bookkeeping(monkeypatch, stage):
    from tools.search_tool import SearchTool

    tool = SearchTool()
    tool.max_execution_seconds = .15
    release, cancelled = threading.Event(), threading.Event()

    def blocked(*args):
        release.wait(3)
        try:
            checkpoint()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def execute(storage, **params):
        return object()

    monkeypatch.setattr(tool, "execute", execute)
    monkeypatch.setattr(tool, "_prepare", lambda store, params: (None, store, None, 0))
    monkeypatch.setattr(tool, stage, blocked)
    try:
        with pytest.raises(TimeoutError, match="search_patents"):
            await tool.run(object(), query="battery")
    finally:
        release.set()
    assert await asyncio.to_thread(cancelled.wait, 2)


@pytest.mark.asyncio
async def test_cancelled_columnar_scan_stops_before_next_batch(tmp_path):
    store = DatasetImportService().load_columnar(str(sample(tmp_path / "sample")))
    ready, release, stopped = (threading.Event() for _ in range(3))
    seen = []

    def scan():
        try:
            for _ in store.iter_batches(["patent_number"], batch_size=1):
                seen.append(1)
                ready.set()
                release.wait(3)
        finally:
            stopped.set()

    task = asyncio.create_task(run_cpu(scan))
    assert await asyncio.to_thread(ready.wait, 2)
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert await asyncio.to_thread(stopped.wait, 2)
    assert seen == [1]


@pytest.mark.parametrize("delta", [-1, 0])
def test_staging_charges_evidence_per_attachment(tmp_path, monkeypatch, delta):
    import sqlite3
    from contextlib import closing
    from engine.adapters import staging
    from engine.adapters.importer import PatentDatasetImporter
    from models.patent import PatentRecord
    from patent_agent.domain import ImportReport

    first = PatentRecord(patent_number="US100A1", title="合成", abstract="", application_number="US123")
    second = first.model_copy(update={"patent_number": "US200A1"})
    evidence = first.model_copy(update={"record_type": "application_evidence", "patent_number": ""})
    width = sum(len(record.model_dump_json().encode()) for record in (first, evidence))
    monkeypatch.setattr(staging, "_GROUP_BYTES", 2 * width + delta)
    monkeypatch.setattr(staging, "_BATCH_BYTES", 3 * width - 1)
    attached = []
    original = staging.attach_evidence

    def attach(publication, item):
        attached.append(publication.patent_number)
        original(publication, item)

    monkeypatch.setattr(staging, "attach_evidence", attach)
    with closing(sqlite3.connect(":memory:")) as db:
        stage = staging.Staging(db, lambda: None)
        for record in (second, first, evidence, first):
            stage.add(record)
        frames = stage.frames(PatentDatasetImporter(), ImportReport(), tmp_path, 100, {})
        if delta < 0:
            with pytest.raises(ValueError, match="合并组"):
                list(frames)
            assert attached == ["US100A1"]
        else:
            assert [frame.patent_number.tolist() for frame in frames] == [["US100A1"], ["US200A1"]]
            assert attached == ["US100A1", "US100A1", "US200A1"]


def test_changed_source_during_scan_aborts_before_columnar_commit(tmp_path, monkeypatch):
    from engine.adapters.importer import PatentDatasetImporter

    root = sample(tmp_path / "sample")
    importer = PatentDatasetImporter()
    scan = importer._scan

    def mutate(*args, **kwargs):
        result = scan(*args, **kwargs)
        (root / "google_patents_sample.jsonl").write_text("{}")
        return result

    monkeypatch.setattr(importer, "_scan", mutate)
    with pytest.raises(ValueError, match="解析过程中源文件被修改"):
        DatasetImportService(importer).load_columnar(str(root))
    assert not list(root.glob(".pa-*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["copy", "parse", "verify"])
async def test_directory_task_cancellation_joins_worker_before_cleanup(tmp_path, monkeypatch, phase):
    from patent_agent.api.routes import datasets

    app = await container(tmp_path)
    root = sample(app.settings.data_root / "sample")
    tasks = BackgroundTasks()
    job = await import_directory(LoadRequest(input_dir=str(root)), tasks, app)
    ident = job["import_id"]
    source = app.settings.data_root / ".patentagent" / "uploads" / ident / "source"
    flag = app.directory_jobs[ident]
    ready, release, stopped = (threading.Event() for _ in range(3))

    def block(*args):
        if phase == "copy":
            source.mkdir(parents=True)
        ready.set()
        release.wait(10)
        if source.is_dir() and flag.is_set():
            stopped.set()
        raise InterruptedError("cooperative cancellation")

    owner, attr = {
        "copy": (datasets, "_stage_directory"),
        "parse": (app.dataset_service, "load_columnar"),
        "verify": (ParquetStore, "snapshot"),
    }[phase]
    monkeypatch.setattr(owner, attr, block)
    task = asyncio.create_task(tasks())
    try:
        assert await asyncio.to_thread(ready.wait, 5)
        task.cancel()
        assert await asyncio.to_thread(flag.wait, 2)
        assert source.is_dir() and not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped.is_set() and not source.parent.exists()
    assert (await app.conversation_store.get_import(ident))["error_category"] == "cancelled"
    assert not await app.conversation_store.list_dataset_versions()
