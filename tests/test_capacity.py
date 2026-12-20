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

