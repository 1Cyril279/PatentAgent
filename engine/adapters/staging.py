"""Two-pass external grouping. Only one publication group and output batch are live."""
from collections import Counter
from contextlib import closing
from itertools import groupby
from pathlib import Path
import sqlite3
import tempfile

from engine.adapters.base import PatentAdapter
from engine.adapters.common import record_merge_key, normalized_application_number, merge_patent_records
from engine.adapters.importer import attach_evidence, COVERAGE_FIELDS
from models.patent import PatentRecord
from storage.columnar import ParquetStore, source_hashes

_GROUP_BYTES = 64 * 2**20
_BATCH_BYTES = 16 * 2**20


def _charge_group(size, payload):
    size += len(payload.encode("utf-8"))
    if size > _GROUP_BYTES:
        raise ValueError("单个公开文献合并组超过 64 MiB，请检查重复来源")
    return size


class Staging:
    def __init__(self, db, check):
        self.db = db
        self.check = check
        self.adapters = set()
        self.total = 0
        self.evidence_bytes = 0
        db.execute("PRAGMA temp_store=FILE")
        db.execute("PRAGMA cache_size=-16384")
        db.execute("CREATE TABLE records(doc TEXT, app TEXT, payload TEXT)")

    def add(self, record):
        self.check()
        self.total += 1
        if record.provenance:
            self.adapters.add(record.provenance.source.adapter)
        doc = record_merge_key(record) if record.patent_number and record.record_type == "publication" else None
        app = normalized_application_number(record.application_number)
        payload = record.model_dump_json()
        if doc is None:
            self.evidence_bytes += len(payload.encode())
            if self.evidence_bytes > 64 * 2**20:
                raise ValueError("申请证据超过 64 MiB 报告预算，请按数据集拆分")
        self.db.execute("INSERT INTO records VALUES(?,?,?)", (doc, app, payload))

    def merged(self, report):
        self.db.execute("CREATE INDEX by_doc ON records(doc)")
        self.db.execute("CREATE INDEX by_app ON records(app) WHERE doc IS NULL")
        report.records_parsed = self.total
        report.application_evidence = []
        for payload, in self.db.execute("SELECT payload FROM records WHERE doc IS NULL ORDER BY rowid"):
            self.check()
            report.application_evidence.append(PatentRecord.model_validate_json(payload).model_dump(mode="json"))
        report.application_evidence_count = len(report.application_evidence)
        rows = self.db.execute("SELECT doc,app,payload FROM records WHERE doc IS NOT NULL ORDER BY doc,rowid")
        for _, group in groupby(rows, key=lambda row: row[0]):
            self.check()
            publications = []
            size = 0
            for doc, app, payload in group:
                self.check()
                size = _charge_group(size, payload)
                record = PatentRecord.model_validate_json(payload)
                if app and report.application_evidence_count:
                    for item, in self.db.execute(
                        "SELECT payload FROM records WHERE doc IS NULL AND app=? ORDER BY rowid", (app,),
                    ):
                        self.check()
                        # Each duplicate publication receives its own evidence copy.
                        size = _charge_group(size, item)
                        attach_evidence(record, PatentRecord.model_validate_json(item))
                publications.append(record)
            merged, duplicates, conflicts = merge_patent_records(publications)
            report.duplicates_merged += duplicates
            report.field_conflicts += conflicts
            yield merged[0], size

    def frames(self, importer, report, root, batch_size, metadata):
        fields = Counter()
        languages = Counter()
        truncated = 0
        batch = []
        size = 0
        for record, width in self.merged(report):
            if batch and size + width > _BATCH_BYTES:
                yield PatentAdapter._patents_to_dataframe(batch)
                batch.clear()
                size = 0
            report.records_imported += 1
            for field in COVERAGE_FIELDS:
                fields[field] += bool(getattr(record, field))
            languages[record.language or "und"] += 1
            truncated += sum(t.truncated for t in [*record.localized_titles, *record.localized_abstracts])
            batch.append(record)
            size += width
            if len(batch) >= batch_size or size >= _BATCH_BYTES:
                yield PatentAdapter._patents_to_dataframe(batch)
                batch.clear()
                size = 0
        if batch:
            yield PatentAdapter._patents_to_dataframe(batch)
        report.language_distribution = dict(sorted(languages.items()))
        report.field_coverage = {k: round(v / report.records_imported, 4) for k, v in fields.items()}
        importer.finish_report(root, report, self.adapters, truncated)
        metadata.update(report.model_dump(mode="json"))


def import_columnar(importer, input_dir, source_format="auto", check=lambda: None, batch_size=4096):
    root = Path(input_dir).resolve()
    with tempfile.TemporaryDirectory(dir=root, prefix=".pa-stage-") as folder:
        with closing(sqlite3.connect(Path(folder) / "stage.db")) as db:
            stage = Staging(db, check)
            check()
            sources = source_hashes(root)
            report, _ = importer._scan(root, source_format, stage=stage)
            check()
            if source_hashes(root) != sources:
                raise ValueError("解析过程中源文件被修改")
            adapter = (report.source_formats[0] if len(report.source_formats) == 1 else
                       "multi_source" if report.source_formats else "unknown")
            metadata = {}
            frames = stage.frames(importer, report, root, batch_size, metadata)
            return ParquetStore.build(root, frames, adapter, metadata, check=check)

