"""专利公开趋势分析（WoS PD 公开日期）"""

from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import date
import hashlib
import json

import numpy as np
import pandas as pd

from engine.adapters.common import normalized_application_number
from models.analysis_results import MonthlyTrendResult, YearlyTrendResult, GrowthRateResult


def audit_publication_time_coverage(
    df: pd.DataFrame, data_as_of: str = "",
) -> tuple[dict, list[str]]:
    """Separate partial tail years, historical gaps and publication lag warnings."""
    if df.empty or "year" not in df or "month" not in df:
        return {}, []
    valid = df.dropna(subset=["year", "month"])
    if valid.empty:
        return {}, []
    coverage = {
        int(year): sorted({int(month) for month in group["month"] if 1 <= int(month) <= 12})
        for year, group in valid[["year", "month"]].drop_duplicates().groupby("year")
    }
    latest_year = max(coverage)
    try:
        as_of = date.fromisoformat(str(data_as_of)[:10])
    except (TypeError, ValueError):
        as_of = None
    reference = as_of
    reference_basis = "source_data_as_of" if as_of is not None else "unknown"
    if reference is None:
        dates = pd.to_datetime(df.get("publication_date", df.get("date", pd.Series(dtype=str))), errors="coerce")
        max_date = dates.max()
        if pd.notna(max_date):
            reference = max_date.date()
            reference_basis = "observed_publication_max"
    expected_tail_months = (
        set(range(1, reference.month + 1)) if reference is not None and latest_year == reference.year
        else set(range(1, 13)) if reference is not None else set()
    )
    observed_tail = set(coverage[latest_year])
    calendar_year_partial = len(observed_tail) < 12
    missing_expected_tail = sorted(expected_tail_months - observed_tail)
    historical_gaps = {
        year: sorted(set(range(1, 13)) - set(months))
        for year, months in coverage.items()
        if year < latest_year and len(months) < 12
    }
    metadata = {
        "data_as_of": as_of.isoformat() if as_of is not None else "",
        "coverage_reference_date": reference.isoformat() if reference is not None else "",
        "reference_basis": reference_basis,
        "latest_year": latest_year,
        "latest_year_months_covered": coverage[latest_year],
        "latest_year_is_partial_calendar_year": calendar_year_partial,
        "latest_year_missing_expected_months": missing_expected_tail,
        "historical_missing_months": historical_gaps,
        "publication_lag_possible": calendar_year_partial,
    }
    warnings = []
    if as_of is None:
        warnings.append("来源数据截止日期未知；最大公开日期仅用作观测月份参考，不代表来源更新时点。")
    if calendar_year_partial:
        warnings.append(
            f"尾年 {latest_year} 覆盖 {len(observed_tail)}/12 个月，属于部分自然年；"
            "不得把尾年下降解释为技术衰退。"
        )
    if missing_expected_tail:
        warnings.append(
            (f"截至 {as_of.isoformat()}，尾年缺少预期月份 " if as_of is not None else "按观测公开日期参考月份，尾年缺少月份 ")
            + ",".join(map(str, missing_expected_tail))
            + "；可能存在批次收录缺口。"
        )
    if historical_gaps:
        warnings.append(
            f"{len(historical_gaps)} 个历史年份存在缺月，年度比较可能受批次缺口影响。"
        )
    if calendar_year_partial:
        warnings.append("专利公开存在法定与数据库收录滞后，近期公开量通常会低估最终水平。")
    return metadata, warnings


def compute_monthly_trend(df: pd.DataFrame) -> MonthlyTrendResult:
    """月度公开量趋势"""
    monthly = (
        df.groupby(['year', 'month']).size()
        .reset_index(name='count')
        .sort_values(['year', 'month'])
    )
    data = [
        {"year_month": f"{int(r['year'])}-{int(r['month']):02d}", "count": int(r['count'])}
        for _, r in monthly.iterrows()
    ]
    return MonthlyTrendResult(result_type="monthly_trend", data=data)


def compute_yearly_trend(df: pd.DataFrame) -> YearlyTrendResult:
    """年度公开量趋势"""
    yearly = df.groupby('year').size().reset_index(name='count').sort_values('year')
    data = [
        {"year": int(r['year']), "count": int(r['count'])}
        for _, r in yearly.iterrows()
    ]
    return YearlyTrendResult(result_type="yearly_trend", data=data)


def compute_growth_rate(df: pd.DataFrame) -> GrowthRateResult:
    """年增长率"""
    yearly = df.groupby('year').size().reset_index(name='count').sort_values('year')
    counts = yearly['count'].values
    data = []
    for i, (_, row) in enumerate(yearly.iterrows()):
        year = int(row['year'])
        count = int(row['count'])
        if i > 0 and counts[i-1] > 0:
            growth = round((count - counts[i-1]) / counts[i-1], 3)
        else:
            growth = 0.0
        data.append({"year": year, "count": count, "growth_rate": growth})
    return GrowthRateResult(result_type="growth_rate", data=data)


def compute_ipc_counts(df: pd.DataFrame) -> list[dict]:
    """IPC 辅助统计"""
    all_ipcs = []
    for codes in df['ipc'].dropna():
        all_ipcs.extend([code.strip()[:4] for code in codes.split(';')])
    ipc_ctr = Counter(all_ipcs)
    return [{"ipc": k, "count": v} for k, v in ipc_ctr.most_common()]


DATE_COLUMNS = {
    "publication": "publication_date", "filing": "filing_date",
    "priority": "priority_date", "grant": "grant_date",
}
UNIT_COLUMNS = {
    "publications": "patent_number", "applications": "application_number", "families": "family_id",
}


@dataclass
class TrendUnits:
    # Integer codes keep member lookups independent of row labels and partition boundaries.
    codes: np.ndarray
    labels: pd.Index
    first: pd.Series
    missing: pd.Series

    def member_lists(self, numbers, selected):
        """Emit exact, sorted publication sets, including rows with missing dates."""
        if not len(selected):
            return
        values = numbers.to_numpy()
        if len(self.labels) == len(values):
            # Common case: one publication per unit. Scatter directly into ID order.
            ordered = np.empty(len(values), dtype=object)
            ordered[self.codes] = values
            for number in ordered[selected]:
                yield [number]
            return
        order = np.argsort(self.codes, kind="stable")
        ordered = values[order]
        boundaries = np.concatenate(([0], np.bincount(self.codes).cumsum()))
        for code in selected:
            start, end = boundaries[code:code + 2]
            yield sorted(set(ordered[start:end]))

    def frame(self):
        if self.first.empty:
            return pd.DataFrame(columns=["year", "month", "publication_date"])
        codes, dates = pd.factorize(self.first)
        iso_dates = np.array([value.date().isoformat() for value in dates], dtype=object)
        return pd.DataFrame({
            "year": self.first.dt.year.to_numpy(dtype=int),
            "month": self.first.dt.month.to_numpy(dtype=int),
            "publication_date": iso_dates[codes],
        })


class TrendPopulation:
    """Project the counting fields once for all units sharing a date axis."""

    def __init__(self, storage, date_basis, count_units, ipc_filter=None, applicant_filter=None):
        self.column = DATE_COLUMNS[date_basis]
        columns = ["patent_number", self.column] + [UNIT_COLUMNS[unit] for unit in count_units]
        self.rows = storage.query(
            columns=list(dict.fromkeys(columns)), ipc_filter=ipc_filter, applicant_filter=applicant_filter,
        )
        self.numbers = self.rows["patent_number"].astype(str)
        self.dates = pd.to_datetime(
            self.rows.get(self.column, pd.Series(index=self.rows.index, dtype=str)), errors="coerce",
        )
        self.missing_dates = int(self.dates.isna().sum())

    def group(self, count_unit, year_start=None, year_end=None):
        field = UNIT_COLUMNS[count_unit]
        ids = self.rows[field] if field in self.rows else pd.Series("", index=self.rows.index)
        ids = ids.fillna("").astype(str).str.strip()
        if count_unit == "applications":
            ids = ids.map(normalized_application_number)
        missing = ids.eq("")
        codes, labels = pd.factorize(ids, sort=True)
        # Aggregate across all partitions before applying the requested year window.
        first = self.dates.groupby(codes, sort=True).min().dropna()
        if missing.any():
            first = first.drop(labels.get_loc(""), errors="ignore")
        if year_start is not None:
            first = first[first.dt.year >= year_start]
        if year_end is not None:
            first = first[first.dt.year <= year_end]
        return TrendUnits(codes, labels, first, missing)


def _evidence(units, frame, numbers, chart_type, include_members, page, checkpoint):
    """Stream each bin's exact JSON list into SHA-256 without retaining other pages."""
    membership, hashes, counts = {}, {}, Counter()
    encoder = json.JSONEncoder(sort_keys=True, separators=(",", ":"))
    codes = units.first.index.to_numpy()
    labels = units.labels.to_numpy()[codes]
    dates = frame["publication_date"].to_numpy()
    prefix = 7 if chart_type == "monthly" else 4
    for index, (ident, day, publications) in enumerate(zip(
        labels, dates, units.member_lists(numbers, codes), strict=True,
    )):
        if checkpoint and index % 4096 == 0:
            checkpoint()
        key = day[:prefix]
        group = {"unit_id": ident, "date": day, "publication_numbers": publications}
        if key not in hashes:
            hashes[key] = hashlib.sha256(b"[")
        else:
            hashes[key].update(b",")
        # v1 uses default ASCII escapes. The review signature has a separate UTF-8 contract.
        hashes[key].update(encoder.encode(group).encode("ascii"))
        if include_members and (page is None or page[1] <= counts[key] < page[1] + page[2]):
            membership.setdefault(key, []).append(group)
        counts[key] += 1
    descriptors = {}
    for key, digest in hashes.items():
        digest.update(b"]")
        descriptors[key] = {"unit_count": counts[key], "membership_sha256": digest.hexdigest()}
    return membership, descriptors


def select_trend_population(
    storage, *, date_basis="publication", count_unit="publications", year_start=None,
    year_end=None, ipc_filter=None, applicant_filter=None, chart_type="monthly",
    include_members=True, page=None, phase=nullcontext, checkpoint=None, **_,
):
    """Select all units, or verify one complete bin and emit only its requested page."""
    with phase("trend_population"):
        population = TrendPopulation(storage, date_basis, [count_unit], ipc_filter, applicant_filter)
        units = population.group(count_unit, year_start, year_end)
        if page is not None:
            parts = page[0].split("-")
            mask = units.first.dt.year.eq(int(parts[0]))
            if chart_type == "monthly":
                mask &= units.first.dt.month.eq(int(parts[1]))
            units.first = units.first[mask]
        frame = units.frame()
    with phase("trend_evidence"):
        membership, descriptors = _evidence(
            units, frame, population.numbers, chart_type, include_members, page, checkpoint,
        )
    return frame, membership, {
        "date_basis": date_basis, "count_unit": count_unit, "date_semantics": population.column,
        "missing_date_records": population.missing_dates, "missing_identity_records": int(units.missing.sum()),
        "excluded_missing_unit_or_date": True, "evidence_bins": descriptors,
        "evidence_selector_version": "trend-units-v1",
    }
