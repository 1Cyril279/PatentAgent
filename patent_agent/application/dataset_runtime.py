"""Bounded runtime loading for versioned local patent datasets."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from typing import Any

from patent_agent.application.services import DatasetImportService
from storage.datastore import PatentDataStore


class DatasetRuntimeManager:
    """Resolve a session's immutable dataset version with a small LRU cache."""

    def __init__(self, repository: Any, importer: DatasetImportService, capacity: int = 1, max_bytes: int = 2**31):
        self._pending = {}
        self._cold_load = asyncio.Lock()
        self._sizes = {}
        self.max_bytes = max_bytes
        self.repository = repository
        self.importer = importer
        self.capacity = max(1, capacity)
        self._stores: OrderedDict[str, PatentDataStore] = OrderedDict()

    def register(self, store: PatentDataStore, version_id=None) -> PatentDataStore:
        version_id = version_id or store.snapshot().version_id
        self._sizes[version_id] = (sum(store._info["memory"].get(c, 0) for c in store._df) + store._hashes.nbytes
                                    if store.disk_backed else int(store._df.memory_usage(deep=True).sum()))
        self._stores[version_id] = store
        self._stores.move_to_end(version_id)
        while len(self._stores) > self.capacity or (self._stores and sum(self._sizes.values()) > self.max_bytes):
            key, _ = self._stores.popitem(last=False)
            self._sizes.pop(key)
        return store

    async def get(self, version_id: str) -> PatentDataStore:
        if version_id in self._stores:
            store = self._stores[version_id]
            self._stores.move_to_end(version_id)
            return store
        if version_id not in self._pending:
            task = asyncio.create_task(self._load_serially(version_id))
            self._pending[version_id] = task
            def done(completed):
                self._pending.pop(version_id, None)
                if not completed.cancelled():
                    completed.exception()
            task.add_done_callback(done)
        return await asyncio.shield(self._pending[version_id])

    async def _load_serially(self, version_id):
        # Only one version can materialize its hot columns at a time. Waiters
        # share the shielded task and a concurrent publication may satisfy it.
        async with self._cold_load:
            if version_id in self._stores:
                self._stores.move_to_end(version_id)
                return self._stores[version_id]
            return await self._load(version_id)

    async def _load(self, version_id):
        record = await self.repository.get_dataset_version(version_id)
        if not record:
            raise KeyError(version_id)
        source = record.get("storage_path") or record.get("source_root")
        if not source:
            sources = record.get("sources") or []
            source = sources[0] if sources else ""
        if not source:
            raise ValueError("数据集版本没有可读取的存储路径")
        adapter = record.get("adapter") or "auto"
        if adapter not in {
            "auto", "wos_dii", "google_patents_jsonl", "uspto_grant_xml",
            "uspto_file_wrapper_json", "canonical_jsonl",
        }:
            adapter = "auto"
        report = record.get("import_report") or {}
        if report.get("column_manifest_sha256"):
            from storage.columnar import ParquetStore
            try:
                store = await asyncio.to_thread(ParquetStore.open, source, report)
            except (OSError, KeyError, ValueError) as exc:
                raise ValueError("requires_reimport: 列式数据缺失或损坏") from exc
        else:
            store = await asyncio.to_thread(self.importer.load, source, adapter)
        actual = await asyncio.to_thread(store.snapshot)
        if record.get("fingerprint_scheme") != actual.fingerprint_scheme or record.get("content_hash") != actual.content_hash:
            raise ValueError("requires_reimport: 数据集内容或指纹规范已改变，历史版本不能重新绑定")
        persisted_report = record.get("import_report") or {}
        if persisted_report:
            store._import_report.update(persisted_report)
        store._dataset_id_override = record["dataset_id"]
        store._version_id_override = record["id"]
        return self.register(store, version_id)

    async def for_session(
        self, session_id: str | None, fallback: PatentDataStore | None,
    ) -> PatentDataStore | None:
        if session_id is None:
            return fallback
        session = await self.repository.get_session(session_id, required=False)
        if session is None:
            raise KeyError(session_id)
        if not session.get("dataset_version_id"):
            return None
        return await self.get(session["dataset_version_id"])
