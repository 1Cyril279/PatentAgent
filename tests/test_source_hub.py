import asyncio
import json
from types import SimpleNamespace

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from patent_agent.api.routes.source_hub import router
from patent_agent.application.data_sources import catalog, connectors, hub
from patent_agent.application.data_sources.contracts import Job, Source
from patent_agent.application.services import DatasetImportService
from patent_agent.infrastructure import AppContainer, AppSettings
from storage.conversation_store import ConversationStore


@pytest.fixture
def manager(tmp_path):
    settings = AppSettings(
        project_root=tmp_path,
        data_root=tmp_path / "data",
        input_dir=str(tmp_path / "data"),
        session_db=tmp_path / "db.sqlite",
        cors_origins=(),
    )
    c = AppContainer(settings)
    c.conversation_store = ConversationStore(settings.session_db)
    asyncio.run(c.conversation_store.initialize())
    c.dataset_service = DatasetImportService()
    c.store = SimpleNamespace(
        get_all=lambda: pd.DataFrame(
            [
                {
                    "patent_number": "CN-123456-A",
                    "title": "电池一",
                    "abstract": "固态电池",
                    "publication_date": "2025-03-01",
                },
                {
                    "patent_number": "CN123456B",
                    "title": "电池二",
                    "abstract": "电池",
                    "publication_date": "2025-07-01",
                },
                {"patent_number": "US1000000A", "title": "电池", "abstract": "US"},
            ]
        )
    )
    return hub.Hub(c)


def submit(h, sources=None, **kw):
    job = Job(name="测试", query="电池", sources=sources or ["local_search"], **kw)
    key = h.preview(job)["preview_id"]
    run = h.confirm(key)
    assert h.confirm(key) == run
    return run


def state(h, run):
    with h.tx() as db:
        return dict(db.execute("SELECT * FROM hub_runs WHERE id=?", (run,)).fetchone())


def rest(h, **kw):
    cfg = Source(
        kind="rest",
        name="provider",
        endpoint="https://example.org/api",
        retain=True,
        **kw,
    )
    key = h.save(cfg)
    with h.tx() as db:
        db.execute("UPDATE hub_sources SET enabled=1,verified=1 WHERE id=?", (key,))
    return key


def test_local_publish(manager):
    async def scenario():
        run = submit(manager)
        await manager.step()
        assert state(manager, run)["state"] == "completed"
        assert len(manager.records(run)) == 2
        version = await manager.publish(run)
        assert await manager.publish(run) == version
        assert manager.container.store.snapshot().record_count == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("pages", [1, 10, 100])
def test_local_cursor_reads_each_dense_row_once(pages):
    size = 3
    frame = pd.DataFrame({
        "patent_number": [f"CN{n:06}A" for n in range(size * pages)],
        "title": "电池", "publication_date": "2025-03-01",
    })
    reads = []

    def read(rows, columns):
        reads.extend(range(rows.start, rows.stop))
        return frame.iloc[rows]

    source = SimpleNamespace(store=SimpleNamespace(record_count=len(frame), take_rows=read))
    job = Job(name="local", query="电池", sources=["local_search"])
    cursor = ""
    ids = []
    for _ in range(pages):
        records, cursor = connectors.library(source, job, cursor, size)
        ids.extend(item.patent_number for item in records)
    assert cursor == ""
    assert reads == list(range(len(frame)))
    assert ids == frame["patent_number"].tolist()


def test_local_resume_rejects_cursor_of_reordered_version(manager):
    from storage.datastore import PatentDataStore

    frame = pd.DataFrame({
        "patent_number": [f"CN{n:06}A" for n in range(130)],
        "title": "电池", "publication_date": "2025-03-01",
    })
    manager.store = PatentDataStore(frame)
    run = submit(manager, limit=200)
    asyncio.run(manager.step())
    assert state(manager, run)["cursor"] == "100"
    manager.container.store = PatentDataStore(frame.iloc[::-1].reset_index(drop=True))
    resumed = hub.Hub(manager.container)
    asyncio.run(resumed.step())
    assert state(resumed, run)["reason"] == "library_changed"
    assert len(resumed.records(run)) == 100
    with resumed.tx(write=False) as db:
        assert db.execute("SELECT count(*) FROM hub_calls WHERE run=?", (run,)).fetchone()[0] == 1


def test_report_and_pages_share_one_completed_merge(manager, monkeypatch):
    run = submit(manager)
    asyncio.run(manager.step())
    calls = []
    merge = hub.merge_patent_records

    def count_merge(records):
        calls.append(1)
        return merge(records)

    monkeypatch.setattr(hub, "merge_patent_records", count_merge)
    assert len(manager.records(run)) == manager.report(run)["total"] == 2
    assert len(manager.records(run)) == 2
    assert len(calls) == 1


def test_partial_and_bulk(manager):
    run = submit(manager, limit=1)
    asyncio.run(manager.step())
    assert state(manager, run)["state"] == "partial"
    with pytest.raises(ValueError):
        asyncio.run(manager.publish(run))
    run = submit(
        manager, ["local_bulk"], operation="bulk", start="2025-03-01", end="2025-07-01"
    )
    asyncio.run(manager.step())
    assert state(manager, run)["state"] == "queued"
    resumed = hub.Hub(manager.container)
    for _ in range(3):
        asyncio.run(resumed.step())
    assert state(manager, run)["state"] == "completed"
    assert [r.normalized_patent_number for r in manager.records(run)] == ["CN123456A"]


def test_shared_reservation_and_lease(manager):
    key = rest(manager, cost=7, daily=10, monthly=20)
    run = submit(manager, [key], budget=10)
    submit(manager, [key], budget=10)
    first = manager.claim()
    second = manager.claim()
    assert first["id"] == run and first["id"] != second["id"]
    spec = json.loads(first["spec"])
    c = spec["sources"][0]
    args = (c, Source(**c["config"]), Job(**spec["job"]), False)
    manager.reserve(first, *args)
    with pytest.raises(connectors.Failure, match="budget"):
        manager.reserve(second, *args)
    with manager.tx() as db:
        db.execute("UPDATE hub_runs SET lease=0 WHERE id=?", (run,))
    assert manager.claim() is None
    assert state(manager, run)["reason"] == "reconcile"


def test_cursor_and_fallback(manager, monkeypatch):
    calls = []

    async def fake(endpoint, method, params, token):
        calls.append(params)
        if len(calls) == 1:
            return {"items": [{"pub": "CN100A", "name": "cell"}], "next": "page2"}
        raise connectors.Failure("network")

    monkeypatch.setattr(connectors, "http_json", fake)
    src = rest(manager, cost=0, priority=1)
    run = submit(manager, [src, "local_search"])
    for _ in range(3):
        asyncio.run(manager.step())
    assert calls[-1]["cursor"] == "page2"
    assert state(manager, run)["state"] == "completed"
    assert len(manager.records(run)) == 2


def test_zero_no_fallback(manager, monkeypatch):
    async def fake(*_):
        return {"items": []}

    monkeypatch.setattr(connectors, "http_json", fake)
    run = submit(manager, [rest(manager, cost=0, priority=1), "local_search"])
    asyncio.run(manager.step())
    assert state(manager, run)["state"] == "completed"
    assert manager.records(run) == []


def test_revision_and_authorization(manager):
    src = rest(manager, cost=0)
    key = manager.preview(Job(name="中国", query="battery", sources=[src]))[
        "preview_id"
    ]
    manager.save(
        Source(kind="rest", endpoint="https://example.org", name="new"), src, 1
    )
    with pytest.raises(ValueError, match="source_changed"):
        manager.confirm(key)
    with pytest.raises(ValueError):
        submit(manager, [src])


def test_no_foreign_credential_or_catalog(manager, monkeypatch):
    monkeypatch.setenv("PATENT_SOURCE_A_TOKEN", "private")
    monkeypatch.setenv("PATENT_SOURCE_A_TARGET", "https://other.org")
    with pytest.raises(connectors.Failure, match="auth"):
        connectors.secret(
            Source(
                kind="rest", name="x", endpoint="https://example.org", credential="A"
            )
        )
    monkeypatch.delenv("PATENTAGENT_MCP_CATALOG", raising=False)
    with pytest.raises(ValueError, match="not_trusted"):
        asyncio.run(catalog.install("missing"))


def test_api(manager):
    app = FastAPI()
    app.include_router(router)
    app.state.container = manager.container
    app.state.source_hub = manager
    client = TestClient(app)
    assert client.get("/api/v1/hub").status_code == 403
    client.headers["x-patent-hub"] = "1"
    mapping = client.post(
        "/api/v1/preview-mapping",
        json={
            "config": {
                "name": "example",
                "kind": "rest",
                "endpoint": "https://example.org/search",
            },
            "sample": {"items": [{"pub": "CN-123-A", "name": "cell"}]},
        },
    )
    assert mapping.json()["items"][0]["missing"] == ["abstract", "publication_date"]
    assert (
        client.get(
            "/api/v1/hub", headers={"Origin": "https://foreign.example"}
        ).status_code
        == 403
    )
    assert len(client.get("/api/v1/hub").json()["sources"]) == 3
    preview = client.post(
        "/api/v1/previews",
        json={"sources": ["local_search"], "name": "x", "query": "电池"},
    ).json()
    run = client.post(
        "/api/v1/runs", json={"preview_id": preview["preview_id"]}
    ).json()["run_id"]
    for action in ("pause", "resume", "cancel"):
        assert (
            client.post(
                "/api/v1/runs/" + run + "/actions", json={"action": action}
            ).status_code
            == 200
        )
    assert manager.claim() is None


def test_bigquery_bound_parameters_and_dry_run(monkeypatch):
    from patent_agent.application.data_sources import bigquery

    calls = []

    async def mock(endpoint, method, params, token):
        calls.append(params)
        if params.get("dryRun"):
            return {"totalBytesProcessed": "42"}
        row = {
            "publication_number": "CN-100-A",
            "title_localized": [{"language": "zh", "text": "电池"}],
        }
        return {"jobComplete": True, "rows": [{"f": [{"v": json.dumps(row)}]}]}

    monkeypatch.setattr(bigquery, "http_json", mock)
    s = Source(
        kind="bigquery", project="sample-project", name="test", cost=1, max_bytes=100
    )
    s._token = "test-token"
    job = Job(name="test", query="电池", sources=["bq"])
    result, cursor = asyncio.run(bigquery.fetch_page(s, job, "", 10))
    assert result[0].normalized_patent_number == "CN100A" and not cursor
    assert calls[0]["dryRun"] and calls[1]["maximumBytesBilled"] == "100"
    assert "电池" not in calls[1]["query"]
    assert "test-token" not in s.model_dump_json()
    s.max_bytes = 20
    with pytest.raises(connectors.Failure, match="budget"):
        asyncio.run(bigquery.fetch_page(s, job, "", 10))
    assert len(calls) == 3


def test_plan_deduplicates_and_hands_over(manager, monkeypatch):
    clock = [1800000000]
    monkeypatch.setattr(hub, "now", lambda: clock[0])
    first = submit(manager, interval_hours=1)
    asyncio.run(manager.step())
    assert state(manager, first)["state"] == "completed"
    with manager.tx() as db:
        db.execute("UPDATE hub_mode SET service=1")
    clock[0] += 13200
    assert manager.claim() is None
    service = hub.Hub(manager.container)
    claimed = service.claim(True)
    assert claimed and claimed["id"] != first
    assert manager.claim(True) is None
    clock[0] += 121
    recovered = service.claim(True)
    assert recovered["id"] == claimed["id"] and recovered["owner"] != claimed["owner"]
    with manager.tx() as db:
        assert manager.owned(db, claimed) is None
        assert db.execute("SELECT COUNT(*) FROM hub_runs").fetchone()[0] == 2


def test_probe_and_paused_paid_request(manager, monkeypatch):
    src = rest(manager, cost=1, daily=10, monthly=100)
    job = Job(name="test", sources=[src], query="电池", budget=2)
    run = manager.confirm(manager.preview(job, True)["preview_id"])

    async def fail(*args):
        raise connectors.Failure("network")

    monkeypatch.setattr(hub, "fetch", fail)
    asyncio.run(manager.step())
    assert state(manager, run)["reason"] == "reconcile"
    with manager.tx() as db:
        assert db.execute("SELECT status FROM hub_calls").fetchone()[0] == "unknown"
    assert not manager.claim()


def test_windows_key_never_returned(manager):
    pytest.importorskip("win32crypt")
    src = rest(manager, cost=0)
    manager.credential(src, 1, "example-credential")
    with manager.tx() as db:
        row = db.execute("SELECT * FROM hub_sources WHERE id=?", (src,)).fetchone()
        assert row["rev"] == 2 and not row["verified"]
        assert "example-credential" not in row["config"]
    s = Source.model_validate_json(row["config"])
    manager.bind_secret(s, src, 2)
    assert connectors.secret(s) == "example-credential"
    assert "example-credential" not in s.model_dump_json()


def test_patsnap_detail_no_family_substitution(monkeypatch):
    async def mock(endpoint, method, params, token):
        assert params["replace_by_related"] == 0 and params["pn"] == "CN123A"
        return {
            "data": {
                "patent_detail": {
                    "pn": "CN123A",
                    "pbdt": 20240509,
                    "title": [{"lang": "CN", "text": "中文标题"}],
                    "claims": [
                        {"lang": "CN", "claim_text": "第一项"},
                        {"lang": "CN", "claim_text": "其他", "pn_related": "CN456B"},
                    ],
                }
            }
        }

    monkeypatch.setattr(connectors, "http_json", mock)
    s = Source(name="D009", kind="patsnap", operation="detail")
    s._token = "test"
    result, _ = asyncio.run(
        connectors.patsnap(
            s, Job(name="test", query="CN123A", sources=["d"], operation="detail")
        )
    )
    assert result[0].publication_date == "2024-05-09"
    assert [item.text for item in result[0].raw_claims] == ["第一项"]


def test_serp_search_and_identity(monkeypatch):
    async def mock(endpoint, method, params, token):
        assert params["engine"] == "google_patents" and params["country"] == "CN"
        return {
            "organic_results": [{"patent_id": "patent/CN456A/en", "title": "电池"}],
            "serpapi_pagination": {"next": "https://example.invalid/"},
        }

    monkeypatch.setattr(connectors, "http_json", mock)
    s = Source(name="serp", kind="serpapi")
    s._token = "example"
    result, cur = asyncio.run(
        connectors.serp(s, Job(name="test", query="电池", sources=["s"]), "")
    )
    assert result[0].normalized_patent_number == "CN456A" and cur == "2"
