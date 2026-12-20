"""WoS Derwent adapter — wraps existing PatentMiner parse logic."""

import os
import hashlib

from engine.adapters.base import PatentAdapter
from engine.adapters.common import normalized_document_number, split_publication_number
from engine.parser import PatentMiner
from models.patent import DataSource, FullPatent, Party, RecordProvenance


class WoSAdapter(PatentAdapter):
    name = "wos"
    display_name = "Web of Science Derwent"
    # 3.0: PN 多公开号、CP 专利引证、CR 非专利文献与日期别名修正。
    version = "4.2"

    def detect(self, filepath: str) -> bool:
        if not filepath.lower().endswith('.txt'):
            return False
        try:
            with open(filepath, 'r', encoding='utf-8-sig') as f:
                head = f.read(4096)
            return (
                'FN Clarivate' in head or 'FN Thomson Reuters' in head or
                ('VR 1.0' in head and '\nPT ' in f"\n{head}")
            )
        except Exception:
            return False

    def parse_file(self, filepath: str) -> list[FullPatent]:
        return list(self.iter_file(filepath))

    def iter_file(self, filepath):
        miner = PatentMiner(input_dir=os.path.dirname(filepath))
        for row in miner.iter_txt(filepath):
            patent_number = str(row.get('patent_number', ''))
            jurisdiction, _, kind_code = split_publication_number(patent_number)
            source_record_id = str(row.get('source_record_id', ''))
            applicant_names = _split(row.get('applicants', ''))
            inventor_names = _split(row.get('inventors', ''))
            fp = FullPatent(
                patent_number=patent_number,
                normalized_patent_number=normalized_document_number(patent_number),
                source_record_id=source_record_id,
                publication_numbers=_split(row.get('publication_numbers', '')),
                title=str(row.get('title', '')),
                abstract=str(row.get('abstract', '')),
                applicants=applicant_names,
                inventors=inventor_names,
                ipc_codes=_split(row.get('ipc', '')),
                cpc_codes=[],
                publication_date=str(row.get('publication_date', '')),
                priority_date=str(row.get('priority_date', '')),
                priority_numbers=_split(row.get('priority_numbers', '')),
                claims=[],
                description='',
                forward_citations=[],
                backward_citations=_split(row.get('cited_refs', '')),
                non_patent_references=_split_lines(row.get('non_patent_references', '')),
                family_members=_split(row.get('family_members', '')),
                family_details=_split(row.get('family_details', '')),
                legal_status='',
                jurisdiction=jurisdiction,
                kind_code=kind_code,
                source_file=os.path.basename(filepath),
                imported_at='',
                applicant_parties=[
                    Party(name=name, role="applicant", source_role="AE")
                    for name in applicant_names
                ],
                inventor_parties=[
                    Party(name=name, role="inventor", source_role="AU")
                    for name in inventor_names
                ],
                provenance=RecordProvenance(
                    source=DataSource(
                        adapter=self.name, source_name=self.display_name,
                        source_uri="https://www.webofscience.com/",
                        license_note="User-supplied Derwent export; redistribution is not implied.",
                    ),
                    source_record_id=source_record_id,
                    source_file=os.path.basename(filepath),
                    raw_record_hash=hashlib.sha256(
                        f"{source_record_id}\0{patent_number}".encode()
                    ).hexdigest(),
                ),
            )
            yield fp
        self.parse_diagnostics = miner.last_parse_diagnostics


def _split(val) -> list[str]:
    if not val or not isinstance(val, str):
        return []
    return [s.strip() for s in val.split(';') if s.strip()]


def _split_lines(val) -> list[str]:
    if not val or not isinstance(val, str):
        return []
    return [s.strip() for s in val.splitlines() if s.strip()]
