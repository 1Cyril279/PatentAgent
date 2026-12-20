"""Persistent source registry, immutable task snapshots and page-level budget accounting."""

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from engine.adapters.common import merge_patent_records
from models.patent import PatentRecord
from patent_agent.application.acquisitions import write_canonical_jsonl
from patent_agent.application.dataset_publication import publish_dataset

from .connectors import Failure, fetch
from .contracts import Job, Source


def uid():
    return uuid4().hex


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def now():
    return int(time.time())


SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_sources(
 id TEXT PRIMARY KEY, rev INTEGER, config TEXT, enabled INTEGER, verified INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS hub_releases(id TEXT PRIMARY KEY,image TEXT);
CREATE TABLE IF NOT EXISTS hub_secrets(source TEXT PRIMARY KEY, rev INTEGER, cipher BLOB);
CREATE TABLE IF NOT EXISTS hub_versions(source TEXT,rev INTEGER,config TEXT,PRIMARY KEY(source,rev));
CREATE TABLE IF NOT EXISTS hub_events(id INTEGER PRIMARY KEY, ts INTEGER,action TEXT,target TEXT);
CREATE TABLE IF NOT EXISTS hub_previews(id TEXT PRIMARY KEY, expires INTEGER,spec TEXT,run TEXT);
CREATE TABLE IF NOT EXISTS hub_plans(
 id TEXT PRIMARY KEY,spec TEXT,enabled INTEGER,next_at INTEGER,last_run TEXT);
CREATE TABLE IF NOT EXISTS hub_runs(
 id TEXT PRIMARY KEY, spec TEXT, plan TEXT, state TEXT, ts INTEGER, due INTEGER,
 owner TEXT DEFAULT '', lease INTEGER DEFAULT 0, pos INTEGER DEFAULT 0, cursor TEXT DEFAULT '',
 attempts INTEGER DEFAULT 0, reason TEXT DEFAULT '', version TEXT DEFAULT '', dataset TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS hub_due ON hub_runs(state,due);
CREATE TABLE IF NOT EXISTS hub_pages(
 run TEXT, cursor TEXT,next TEXT,source TEXT,qty INTEGER,data TEXT,PRIMARY KEY(run,cursor));
CREATE TABLE IF NOT EXISTS hub_calls(
 id TEXT PRIMARY KEY,run TEXT,source TEXT,pool TEXT,ts INTEGER,amount INTEGER,status TEXT);
CREATE INDEX IF NOT EXISTS hub_spend ON hub_calls(pool,ts);
CREATE INDEX IF NOT EXISTS hub_history ON hub_calls(run);
CREATE TABLE IF NOT EXISTS hub_mode(id INTEGER PRIMARY KEY,service INTEGER,heartbeat INTEGER);
INSERT OR IGNORE INTO hub_mode VALUES(1,0,0);
"""


class Hub:
    def __init__(self, container):
        self.container = container
        self.store = container.store
        self._bound_store = None
        self._merged = None
        self.path = container.conversation_store.db_path
        with self.tx() as db:
            db.executescript(SCHEMA)
            for operation in ("search", "detail", "bulk"):
                cfg = Source(
                    name="本机数据 · " + operation,
                    kind="library",
                    operation=operation,
                    cost=0,
                    retain=True,
                )
                db.execute(
                    "INSERT OR IGNORE INTO hub_sources VALUES(?,1,?,1,1)",
                    ("local_" + operation, cfg.model_dump_json()),
                )

    @contextmanager
    def tx(self, *, write=True):
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def event(db, action, target):
        db.execute(
            "INSERT INTO hub_events(ts,action,target) VALUES(?,?,?)",
            (now(), action, target),
        )

    def save(self, s, ident="", rev=0):
        with self.tx() as db:
            if ident:
                db.execute(
                    "INSERT OR IGNORE INTO hub_versions SELECT id,rev,config FROM hub_sources WHERE id=?",
                    (ident,),
                )
                if (
                    ident.startswith("local_")
                    or not db.execute(
                        "UPDATE hub_sources SET rev=rev+1,config=?,enabled=0,verified=0 WHERE id=? AND rev=?",
                        (s.model_dump_json(), ident, rev),
                    ).rowcount
                ):
                    raise ValueError("revision_conflict")
                db.execute("DELETE FROM hub_secrets WHERE source=?", (ident,))
            else:
                ident = uid()
                db.execute(
                    "INSERT INTO hub_sources VALUES(?,1,?,0,0)",
                    (ident, s.model_dump_json()),
                )
            self.event(db, "save", ident)
            return ident

    def credential(self, key, rev, token):
        import win32crypt

        cipher = win32crypt.CryptProtectData(
            token.encode(), "PatentAgent", key.encode(), None, None, 1
        )
        with self.tx() as db:
            if not db.execute(
                "UPDATE hub_sources SET rev=rev+1,enabled=0,verified=0 WHERE id=? AND rev=?",
                (key, rev),
            ).rowcount:
                raise ValueError("revision_conflict")
            db.execute(
                "INSERT OR REPLACE INTO hub_secrets VALUES(?,?,?)",
                (key, rev + 1, cipher),
            )
            self.event(db, "credential", key)

    def bind_secret(self, s, key, rev):
        with self.tx(write=False) as db:
            row = db.execute(
                "SELECT cipher FROM hub_secrets WHERE source=? AND rev=?", (key, rev)
            ).fetchone()
        if row:
            try:
                import win32crypt

                s._token = win32crypt.CryptUnprotectData(
                    row[0], key.encode(), None, None, 1
                )[1].decode()
            except Exception:  # noqa: BLE001 - DPAPI errors must not expose credential data
                raise Failure("auth") from None

    def preview(self, job, probe=False):
        candidates = []
        if probe and (len(job.sources) != 1 or job.interval_hours):
            raise ValueError("invalid_probe")
        with self.tx() as db:
            for key in job.sources:
                row = db.execute(
                    "SELECT * FROM hub_sources WHERE id=?", (key,)
                ).fetchone()
                if not row or not probe and not (row["enabled"] and row["verified"]):
                    raise ValueError("source_disabled")
                s = Source.model_validate_json(row["config"])
                if not s.retain or s.operation != job.operation:
                    raise ValueError("未授权留存或操作不匹配")
                if s.kind == "epo" and (
                    job.region
                    or job.start
                    or job.end
                    or job.limit > 1000
                    or len(job.sources) > 1
                ):
                    raise ValueError(
                        "EPO 须单独选择，清空地区和日期并使用 CQL，最多 1000 条"
                    )
                if s.kind == "serpapi" and (job.start or job.end):
                    raise ValueError("该模板尚未验证日期筛选")
                if s.kind in ("rest", "mcp", "local_mcp"):
                    if s.kind != "rest" and not s.tool_hash:
                        raise ValueError("请先发现并绑定 MCP 工具")
                    for field in ("region", "start", "end"):
                        if getattr(job, field) and field not in s.params.values():
                            raise ValueError("filter_not_supported:" + field)
                if (
                    s.cost is None
                    or s.cost > job.budget
                    or s.cost > min(s.daily, s.monthly)
                ):
                    if not probe and "budget" in job.fallback:
                        continue
                    raise ValueError("budget_required")
                candidates.append(
                    {"id": key, "rev": row["rev"], "config": s.model_dump()}
                )
            if not candidates:
                raise ValueError("无可用来源，请检查费用上界和授权额度")
            candidates.sort(key=lambda item: item["config"]["priority"])
            spec = {
                "job": job.model_dump(mode="json"),
                "sources": candidates,
                "probe": probe,
            }
            key = uid()
            db.execute("DELETE FROM hub_previews WHERE expires<?", (now(),))
            db.execute(
                "INSERT INTO hub_previews VALUES(?,?,?,NULL)",
                (key, now() + 300, dump(spec)),
            )
            months = 1
            if job.operation == "bulk":
                last = job.end - timedelta(days=1)
                months = (
                    (last.year - job.start.year) * 12 + last.month - job.start.month + 1
                )
            return {"preview_id": key, "parts": months, **spec}

    @staticmethod
    def enqueue(db, spec, plan=""):
        run = uid()
        db.execute(
            "INSERT INTO hub_runs(id,spec,plan,state,ts,due) VALUES(?,?,?,'queued',?,?)",
            (run, spec, plan, now(), now()),
        )
        return run

    def confirm(self, key):
        with self.tx() as db:
            p = db.execute("SELECT * FROM hub_previews WHERE id=?", (key,)).fetchone()
            if not p or p["expires"] < now():
                raise ValueError("preview_expired")
            if p["run"]:
                return p["run"]
            spec = json.loads(p["spec"])
            for c in spec["sources"]:
                if not db.execute(
                    "SELECT 1 FROM hub_sources WHERE id=? AND rev=? AND (enabled=1 OR ?)",
                    (c["id"], c["rev"], spec["probe"]),
                ).fetchone():
                    raise ValueError("source_changed")
            interval = spec["job"]["interval_hours"]
            plan = uid() if interval else ""
            run = self.enqueue(db, p["spec"], plan)
            if plan:
                db.execute(
                    "INSERT INTO hub_plans VALUES(?,?,1,?,?)",
                    (plan, p["spec"], now() + interval * 3600, run),
                )
            db.execute("UPDATE hub_previews SET run=? WHERE id=?", (run, key))
            self.event(db, "confirm", run)
            return run

    def claim(self, service=False):
        with self.tx() as db:
            if (
                bool(db.execute("SELECT service FROM hub_mode").fetchone()[0])
                != service
            ):
                return
            if service:
                db.execute("UPDATE hub_mode SET heartbeat=?", (now(),))
            for plan in db.execute(
                "SELECT * FROM hub_plans WHERE enabled=1 AND next_at<=?", (now(),)
            ).fetchall():
                last = db.execute(
                    "SELECT * FROM hub_runs WHERE id=?", (plan["last_run"],)
                ).fetchone()
                if last["state"] not in ("completed", "cancelled"):
                    continue
                spec = json.loads(plan["spec"])
                job = spec["job"]
                if (
                    job["operation"] == "search"
                    and not job["end"]
                    and last["state"] == "completed"
                    and all(
                        s["config"]["kind"]
                        in ("library", "rest", "mcp", "local_mcp", "bigquery")
                        and "start" in s["config"]["params"].values()
                        for s in spec["sources"]
                    )
                ):
                    since = datetime.fromtimestamp(last["ts"], UTC).date() - timedelta(
                        days=3
                    )
                    job["start"] = max(job["start"] or "", str(since))
                run = self.enqueue(db, dump(spec), plan["id"])
                db.execute(
                    "UPDATE hub_plans SET last_run=?,next_at=? WHERE id=?",
                    (run, now() + job["interval_hours"] * 3600, plan["id"]),
                )
            db.execute(
                """UPDATE hub_runs SET state='blocked',reason='reconcile',owner=''
                       WHERE state='running' AND lease<=? AND EXISTS(
                       SELECT 1 FROM hub_calls WHERE run=hub_runs.id AND amount>0 AND status='reserved')""",
                (now(),),
            )
            db.execute(
                """UPDATE hub_runs SET state='completed',reason='check_publication'
                          WHERE state='publishing' AND lease>0 AND lease<?""",
                (now(),),
            )
            r = db.execute(
                """SELECT * FROM hub_runs WHERE (state='queued' AND due<=?)
                OR (state='running' AND lease<=?) ORDER BY due,rowid LIMIT 1""",
                (now(), now()),
            ).fetchone()
            if not r:
                return
            owner = uid()
            db.execute(
                "UPDATE hub_runs SET state='running',owner=?,lease=? WHERE id=?",
                (owner, now() + 120, r["id"]),
            )
            return dict(r, owner=owner)

    def reserve(self, r, c, s, job, probe):
        with self.tx() as db:
            if not self.owned(db, r):
                raise Failure("cancelled")
            if not db.execute(
                "SELECT 1 FROM hub_sources WHERE id=? AND rev=? AND (enabled OR ?)",
                (c["id"], c["rev"], probe),
            ).fetchone():
                raise Failure("auth")
            if s.cost is None:
                raise Failure("budget")
            pool = s.quota_pool or s.credential or s.endpoint or s.kind
            if s.cost:
                stamp = datetime.now(UTC).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
                for start, cap in [(stamp, s.daily), (stamp.replace(day=1), s.monthly)]:
                    used = db.execute(
                        "SELECT COALESCE(SUM(amount),0) FROM hub_calls WHERE pool=? AND ts>=?",
                        (pool, start.timestamp()),
                    ).fetchone()[0]
                    if used + s.cost > cap:
                        raise Failure("budget")
                spent = db.execute(
                    "SELECT COALESCE(SUM(amount),0) FROM hub_calls WHERE run=?",
                    (r["id"],),
                ).fetchone()[0]
                if spent + s.cost > job.budget:
                    raise Failure("budget")
            call = uid()
            db.execute(
                "INSERT INTO hub_calls VALUES(?,?,?,?,?,?,'reserved')",
                (call, r["id"], c["id"], pool, now(), s.cost),
            )
            return call

    @staticmethod
    def owned(db, r):
        return db.execute(
            "SELECT 1 FROM hub_runs WHERE id=? AND owner=? AND state='running' AND lease>?",
            (r["id"], r["owner"], now()),
        ).fetchone()

    def step_result(self, r, spec, c, s, call, records, cursor, error):
        with self.tx() as db:
            key = r["id"]
            if call:
                status = error.code if error else "success"
                if error and s.cost:
                    status = "unknown"
                db.execute("UPDATE hub_calls SET status=? WHERE id=?", (status, call))
            if not self.owned(db, r):
                return

            def update(state, reason="", delay=0):
                db.execute(
                    "UPDATE hub_runs SET state=?,reason=?,owner='',due=? WHERE id=?",
                    (state, reason, now() + delay, key),
                )

            if error:
                code = error.code
                if s.cost and call:
                    return update("blocked", "reconcile")
                if code in ("limit", "network", "server") and r["attempts"] < s.retries:
                    db.execute(
                        "UPDATE hub_runs SET attempts=attempts+1 WHERE id=?", (key,)
                    )
                    return update(
                        "queued", code, max(error.wait, 2 ** (r["attempts"] + 1))
                    )
                if code in spec["job"]["fallback"] and r["pos"] + 1 < len(
                    spec["sources"]
                ):
                    db.execute("DELETE FROM hub_pages WHERE run=?", (key,))
                    db.execute(
                        "UPDATE hub_runs SET pos=pos+1,attempts=0,cursor='' WHERE id=?",
                        (key,),
                    )
                    self.event(db, "fallback:" + code, key)
                    return update("queued", code, error.wait)
                return update("blocked", code)
            if spec["probe"]:
                if records:
                    db.execute(
                        "UPDATE hub_sources SET verified=1 WHERE id=? AND rev=?",
                        (c["id"], c["rev"]),
                    )
                else:
                    return update("blocked", "empty_probe")
            next_month = bool(
                cursor
                and spec["job"]["operation"] == "bulk"
                and not json.loads(cursor)[1]
            )
            if cursor and (
                cursor == r["cursor"]
                or (not records and not next_month)
                or db.execute(
                    "SELECT 1 FROM hub_pages WHERE run=? AND cursor=?", (key, cursor)
                ).fetchone()
            ):
                return update("partial", "cursor_loop")
            db.execute(
                "INSERT INTO hub_pages VALUES(?,?,?,?,?,?)",
                (
                    key,
                    r["cursor"],
                    cursor,
                    c["id"],
                    len(records),
                    dump([v.model_dump(mode="json") for v in records]),
                ),
            )
            qty = db.execute(
                "SELECT SUM(qty) FROM hub_pages WHERE run=?", (key,)
            ).fetchone()[0]
            if not cursor or spec["probe"]:
                return update("completed")
            if qty >= spec["job"]["limit"] or (
                not next_month
                and "cursor" not in s.params.values()
                and s.kind in ("mcp", "local_mcp", "rest")
            ):
                return update("partial", "more_results")
            db.execute(
                "UPDATE hub_runs SET cursor=?,attempts=0 WHERE id=?", (cursor, key)
            )
            update("queued")

    def _bind_library(self, run, spec):
        """Reject continuation against a different version or reordered cursor."""
        if not hasattr(self.store, "snapshot"):
            return
        if self._bound_store is not self.store:
            identity = self.store.snapshot(audit={})
            order = hashlib.sha256()
            for batch in self.store.iter_batches(["patent_number"]):
                order.update(dump(batch["patent_number"].astype(str).tolist()).encode())
            self._library_id = [identity.version_id, identity.content_hash, order.hexdigest()]
            self._bound_store = self.store
        if "library_id" in spec:
            if spec["library_id"] != self._library_id:
                raise Failure("library_changed")
            return
        if run["cursor"]:
            raise Failure("library_changed")
        spec["library_id"] = self._library_id
        with self.tx() as db:
            if not self.owned(db, run):
                raise Failure("cancelled")
            db.execute("UPDATE hub_runs SET spec=? WHERE id=?", (dump(spec), run["id"]))

    async def step(self, service=False):
        r = await asyncio.to_thread(self.claim, service)
        if not r:
            return False
        spec = json.loads(r["spec"])
        job = Job.model_validate(spec["job"])
        c = spec["sources"][r["pos"]]
        s = Source.model_validate(c["config"])
        call = None
        try:
            if s.kind == "library":
                await asyncio.to_thread(self._bind_library, r, spec)
            with self.tx(write=False) as db:
                qty = db.execute(
                    "SELECT COALESCE(SUM(qty),0) FROM hub_pages WHERE run=?", (r["id"],)
                ).fetchone()[0]
                image = db.execute(
                    "SELECT image FROM hub_releases WHERE id=?", (s.endpoint,)
                ).fetchone()
            size = min(job.limit - qty, 100)
            page = r["cursor"]
            if job.operation == "bulk":
                end = job.end
                if page:
                    first, page = json.loads(page)
                    job.start = date.fromisoformat(first)
                month_end = (job.start.replace(day=28) + timedelta(days=4)).replace(
                    day=1
                )
                job.end = min(end, month_end)
            await asyncio.to_thread(self.bind_secret, s, c["id"], c["rev"])
            call = await asyncio.to_thread(self.reserve, r, c, s, job, spec["probe"])
            records, cursor = await fetch(
                self, s, job, page, size, image[0] if image else ""
            )
            if job.operation == "bulk":
                if cursor:
                    cursor = dump([str(job.start), cursor])
                elif job.end < end:
                    cursor = dump([str(job.end), ""])
            if len(records) > size:
                raise Failure("schema")
            await asyncio.to_thread(self.step_result, r, spec, c, s, call, records, cursor, None)
        except Failure as exc:
            await asyncio.to_thread(self.step_result, r, spec, c, s, call, [], "", exc)
        return True

    def _check_mode(self, service):
        with self.tx(write=False) as db:
            mode = db.execute("SELECT * FROM hub_mode").fetchone()
        if service:
            return bool(mode["service"])
        if mode["service"] and mode["heartbeat"] and mode["heartbeat"] < now() - 150:
            with self.tx() as db:
                changed = db.execute(
                    "UPDATE hub_mode SET service=0 WHERE service=1 AND heartbeat=?",
                    (mode["heartbeat"],),
                )
                if changed.rowcount:
                    self.event(db, "heartbeat_expired", "embedded")
        return True

    async def loop(self, service=False):
        while True:
            try:
                if not await asyncio.to_thread(self._check_mode, service):
                    return
                if await self.step(service):
                    await asyncio.sleep(0.1)
                    continue
            except Exception as error:  # noqa: BLE001 - isolate failures between worker iterations
                logging.getLogger(__name__).warning(
                    "source worker: %s", type(error).__name__
                )
            await asyncio.sleep(2)

    def records(self, key, history=False):
        with self.tx(write=False) as db:
            r = db.execute("SELECT * FROM hub_runs WHERE id=?", (key,)).fetchone()
            if not r:
                raise ValueError("unknown_run")
            final = r["state"] in ("completed", "publishing") and not (history and r["plan"])
            cached = self._merged
            if final and cached and cached[0] == key:
                return cached[1]
            rows = db.execute(
                """SELECT p.data FROM hub_pages p JOIN hub_runs r ON r.id=p.run
                WHERE r.id=? OR (? AND r.plan=? AND r.state='completed' AND r.rowid<(
                    SELECT rowid FROM hub_runs WHERE id=?)) ORDER BY r.rowid DESC,p.rowid""",
                (key, bool(history and r["plan"]), r["plan"], key),
            ).fetchall()
        values = merge_patent_records(
            PatentRecord.model_validate(v) for page in rows for v in json.loads(page[0])
        )[0]
        # Keep only the last immutable run. Scheduled history is assembled
        # afresh because its membership can change when older tasks finish.
        if final and sum(len(page[0]) for page in rows) <= 16 * 1024**2:
            self._merged = key, values
        return values

    def report(self, key):
        values = self.records(key)
        fields = (
            "title",
            "abstract",
            "publication_date",
            "raw_claims",
            "description",
            "family_id",
            "legal_status_as_of",
        )
        with self.tx(write=False) as db:
            attempts = [
                dict(row)
                for row in db.execute(
                    "SELECT source,status,amount,ts FROM hub_calls WHERE run=? ORDER BY rowid",
                    (key,),
                )
            ]
        return {
            "total": len(values),
            "latest": max((r.publication_date for r in values), default=""),
            "coverage": {f: sum(bool(getattr(r, f)) for r in values) for f in fields},
            "attempts": attempts,
        }

    async def publish(self, key):
        with self.tx() as db:
            r = db.execute("SELECT * FROM hub_runs WHERE id=?", (key,)).fetchone()
            if not r or r["state"] != "completed" or json.loads(r["spec"])["probe"]:
                raise ValueError("not_publishable")
            if r["version"]:
                return r["version"]
            db.execute(
                "UPDATE hub_runs SET state='publishing',lease=? WHERE id=?",
                (now() + 3600, key),
            )
        try:
            dataset = "dataset_" + (r["plan"] or key)
            source = (
                Path(self.container.settings.data_root)
                / ".patentagent"
                / "hub"
                / key
                / uid()
            )
            source.mkdir(parents=True)
            records = await asyncio.to_thread(self.records, key, True)
            if not records:
                raise ValueError("no_records")
            file = source / "records.jsonl"
            content_hash = await asyncio.to_thread(write_canonical_jsonl, file, records)
            del records
            manifest = {
                "schema_version": 1,
                "dataset_id": dataset,
                "source_name": "PatentAgent Hub",
                "source_uri": "hub:" + key,
                "retrieved_at": datetime.fromtimestamp(r["ts"], UTC).isoformat(),
                "license_note": "Source-specific terms apply",
                "data_as_of": "",
                "files": [
                    {
                        "path": file.name,
                        "source_format": "canonical_jsonl",
                        "sha256": content_hash,
                    }
                ],
            }
            (source / "patentagent-import.json").write_text(
                dump(manifest), encoding="utf8"
            )
            store = await asyncio.to_thread(
                self.container.dataset_service.load, str(source), "canonical_jsonl"
            )
            if store._import_report.get("records_failed"):
                raise ValueError("invalid_records")
            version, dataset, _ = await publish_dataset(
                self.container,
                store,
                source,
                dataset,
                json.loads(r["spec"])["job"]["name"],
            )
            with self.tx() as db:
                db.execute(
                    "UPDATE hub_runs SET version=?,dataset=?,state='completed' WHERE id=?",
                    (version, dataset, key),
                )
                self.event(db, "publish", key)
            return version
        finally:
            with self.tx() as db:
                db.execute(
                    "UPDATE hub_runs SET state='completed' WHERE id=? AND state='publishing'",
                    (key,),
                )
