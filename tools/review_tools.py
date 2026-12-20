"""Local, deterministic follow-up reviews for annual trends and matrix candidates."""
from datetime import date
import json
import re

import pandas as pd

from engine.trend import TrendPopulation, UNIT_COLUMNS
from models.analysis_results import GenericAnalysisResult
from tools.base import Tool, tool_registry
from tools.runtime import checkpoint


MAX_TERMS = 12
MAX_LENGTH = 100
LIMIT = {"type": "integer", "minimum": 1, "maximum": 25, "default": 8}
WORDS = {"type": "array", "maxItems": MAX_TERMS, "items": {"type": "string", "maxLength": MAX_LENGTH}}
BILINGUAL = (
    ("near infrared", "near-infrared", "NIR", "近红外"),
    ("sorting", "separator", "separation", "分选", "分离"),
    ("textile", "fabric", "纺织", "织物"),
    ("recycling", "recovery", "回收", "再生利用"),
)


def direction(values):
    if len(values) < 2 or not values[0] or not values[-1]:
        return "incomparable"
    return "increase" if values[-1] > values[0] else "decrease" if values[-1] < values[0] else "flat"


def _review_counts(population, year_start, year_end, example_limit):
    """Count all identities but expand only the displayed examples."""
    rows, examples, missing_examples = [], [], []
    example_total = 0
    for unit in UNIT_COLUMNS:
        checkpoint()
        groups = population.group(unit, year_start, year_end)
        assigned = groups.first.dt.year
        annual = assigned.value_counts()
        if unit == "publications":
            start = year_start or (int(annual.index.min()) if len(annual) else None)
            end = year_end or (int(annual.index.max()) if len(annual) else None)
            if start and end and end - start > 500:
                raise ValueError("请选择不超过 501 年的窗口")
            years = list(range(start, end + 1)) if start and end else []
            in_window = population.dates.dt.year.isin(years)
        counts = [int(annual.get(year, 0)) for year in years]
        change = direction(counts)
        rows.append(dict(unit=unit, annual_counts=counts, direction=change,
                         endpoint_delta=counts[-1]-counts[0] if change != "incomparable" else None,
                         sustained_growth=all(a < b for a,b in zip(counts, counts[1:])) if change != "incomparable" else None,
                         without_tail_direction=direction(counts[:-1]), missing_ids=int(groups.missing.sum()),
                         missing_dates=population.missing_dates, coverage_population=len(population.rows)))
        if unit == "publications":
            continue
        sizes = population.numbers.groupby(groups.codes).nunique()
        multiple = assigned[sizes.reindex(assigned.index).gt(1)]
        example_total += len(multiple)
        remaining = example_limit - len(examples)
        if remaining and len(multiple):
            # assigned is in identity order, so stable sorting retains the v1 tie-break.
            selected = multiple.sort_values(kind="stable").head(remaining)
            numbers = groups.member_lists(population.numbers, selected.index.to_numpy())
            for (code, year), members in zip(selected.items(), numbers, strict=True):
                examples.append({"unit": unit, "year": int(year), "unit_id": groups.labels[code],
                                 "publication_numbers": members, "publication_count": len(members),
                                 "member_list_truncated": len(members) > 25})
        missing = population.numbers[groups.missing & in_window]
        example_total += len(missing)
        remaining = example_limit - len(missing_examples)
        if remaining and len(missing):
            for number in missing.sort_values(kind="stable").head(remaining):
                missing_examples.append({"unit": unit, "reason": "missing_identity",
                                         "publication_numbers": [number], "publication_count": 1})
    examples.extend(missing_examples[:example_limit - len(examples)])
    if examples:
        wanted = {number for example in examples for number in example["publication_numbers"]}
        keep = population.numbers.isin(wanted)
        publication_year = dict(zip(population.numbers[keep], population.dates[keep].dt.year))
        for example in examples:
            numbers = example["publication_numbers"]
            if example.get("reason") == "missing_identity":
                example["year"] = int(publication_year[numbers[0]])
            else:
                example["cross_year"] = any(
                    pd.notna(publication_year[number]) and publication_year[number] != example["year"]
                    for number in numbers
                )
                example["publication_numbers"] = numbers[:25]
    return rows, years, examples, example_total


class TrendReview(Tool):
    name = "audit_trend_robustness"
    description = "比较指定日期轴上的年度公开文献数、申请数、真实同族数和去尾年方向。"
    parameters = {
        "date_basis": {"type":"string", "enum":["publication","filing","priority","grant"], "default":"publication"},
        "year_start":{"type":"integer", "minimum":1, "maximum":9999},
        "year_end":{"type":"integer", "minimum":1, "maximum":9999},
        "applicant_filter":{"type":"string", "maxLength":100}, "ipc_filter":WORDS, "example_limit":LIMIT,
    }
    required_fields = ("patent_number",)
    methodology = "年度归属沿用原趋势的最早有效日期。缺标识或端点无观察不作增减比较。"

    async def execute(self, storage, date_basis="publication", year_start=None, year_end=None,
                      applicant_filter=None, ipc_filter=None, example_limit=8):
        _terms(ipc_filter or [])
        if applicant_filter is not None:
            _terms([applicant_filter])
        population = TrendPopulation(storage, date_basis, UNIT_COLUMNS, ipc_filter, applicant_filter)
        rows, years, examples, example_total = _review_counts(population, year_start, year_end, example_limit)
        try:
            cutoff = date.fromisoformat(str(storage.data_as_of())[:10])
        except ValueError:
            cutoff = None
        tail = "unknown" if not cutoff or not years else "partial" if cutoff < date(years[-1],12,31) else "through_year_end"
        valid = {row["direction"] for row in rows} - {"incomparable"}
        verdict = "divergent" if len(valid)>1 else "insufficient" if any(row["direction"]=="incomparable" for row in rows) else "consistent"
        unit_names = {"publications":"公开文献数", "applications":"申请数", "families":"专利族数"}
        directions = {"increase":"增长", "decrease":"下降", "flat":"持平", "incomparable":"不可比"}
        outcomes = []
        for row in rows:
            unit = unit_names[row["unit"]]
            subset = f"（缺标识 {row['missing_ids']} 件，仅统计标识已知记录）" if row["missing_ids"] else ""
            outcomes.append(f"{unit}{subset}{directions[row['direction']]}")
        window = f"{years[0]}–{years[-1]} 年" if years else "无可观察年份"
        conclusion = {"divergent":"可比口径的方向存在分歧", "insufficient":"现有记录不足以比较全部口径",
                      "consistent":"三种口径的首末变化方向一致"}[verdict]
        if not cutoff:
            tail_note = "来源截止日期未知，尾年覆盖无法核实"
        elif tail == "partial":
            tail_note = f"来源截止于 {cutoff.isoformat()}，尾年覆盖不完整"
        else:
            tail_note = f"来源截止于 {cutoff.isoformat()}"
        summary = f"当前范围（{window}）的首末变化为" + "、".join(outcomes) + f"。{conclusion}。{tail_note}。"
        return GenericAnalysisResult(result_type="trend_robustness", data=rows, years=years, date_basis=date_basis,
            verdict=verdict, cutoff=cutoff.isoformat() if cutoff else "", tail_coverage=tail, examples=examples,
            example_total=example_total, examples_truncated=example_total>len(examples),
            summary=summary,
            warnings=["计数方向只描述当前数据范围。缺标识、无端点观察和不完整尾年限制结论。"])


def _terms(items):
    if not isinstance(items, list) or len(items)>MAX_TERMS:
        raise ValueError("扩展词或分类列表最多 12 项")
    if any(not isinstance(word,str) or not word.strip() or len(word)>MAX_LENGTH for word in items):
        raise ValueError("每个词必须为 1–100 个字符")
    return [word.strip() for word in items]


def _axis(term, synonyms):
    base = _terms([term])[0]
    entries = {base.casefold():(base, "original")}
    for word in _terms(synonyms):
        entries.setdefault(word.casefold(), (word,"user"))
    for group in BILINGUAL:
        if set(entries).intersection(word.casefold() for word in group):
            for word in group:
                entries.setdefault(word.casefold(), (word,"dictionary"))
    return list(entries.values())


def _patterns(entries):
    patterns = []
    for term, source in entries:
        left = r"(?<![a-zA-Z0-9_])" if term[0].isascii() and term[0].isalnum() else ""
        right = r"(?![a-zA-Z0-9_])" if term[-1].isascii() and term[-1].isalnum() else ""
        patterns.append((term, source, re.compile(left+re.escape(term)+right,re.I)))
    return patterns


def _review_fields(row):
    fields = {}
    for field in ("title", "abstract"):
        preferred = _text(getattr(row, field, ""))
        if preferred:
            fields[field] = (preferred, {})
        column = f"localized_{field}s_json"
        values = getattr(row, column, None)
        if isinstance(values, str):
            if values in {"", "[]", "null"}:
                continue
            try:
                values = json.loads(values)
            except ValueError:
                continue
        if not isinstance(values, list):
            continue
        seen = {preferred}
        for index, item in enumerate(values):
            if not isinstance(item, dict):
                continue
            value = item.get("text")
            if isinstance(value, str) and value and value not in seen:
                fields[f"{column}[{index}].text"] = (value, {
                    "language": item.get("language", "und"), "index": index,
                })
                seen.add(value)
    return fields


def _hits(patterns, fields):
    hits = []
    for term, origin, pattern in patterns:
        for field, (text, location) in fields.items():
            match = pattern.search(text)
            if match:
                start, end = max(0,match.start()-35), min(len(text),match.end()+35)
                hits.append(dict(term=term, origin=origin, field=field, start=start, end=end, snippet=text[start:end], **location))
                break
    return hits


def _text(value):
    if isinstance(value, str):
        return value
    if value is None or not isinstance(value, (list, tuple, dict)) and pd.isna(value):
        return ""
    return str(value)


def _codes(value):
    if isinstance(value, (list,tuple)):
        return [str(code).strip() for code in value if code]
    return [word.strip() for word in re.split(r"[;,|]", _text(value)) if word.strip()]


def _review_documents(storage):
    """Keep the first record for each publication, even across row groups."""
    columns = ["patent_number", "family_id", "title", "abstract", "localized_titles_json",
               "localized_abstracts_json", "ipc", "cpc_codes"]
    seen = set()
    for frame in storage.iter_batches(columns):
        checkpoint()
        for row in frame.itertuples(index=False):
            if row.patent_number not in seen:
                seen.add(row.patent_number)
                yield row


def _match_level(patterns, fields):
    # Original is first. Only the few retained examples need every match and snippet.
    for _, origin, pattern in patterns:
        if any(pattern.search(text) for text, _ in fields.values()):
            return 2 if origin == "original" else 1
    return 0


def _candidate_rank(item):
    return not item["new"], item["publication"]


class GapReview(Tool):
    name = "search_gap_counterevidence"
    description = "在当前完整范围分轮查找技术手段和用途的原文反证，列出同义扩展、分类线索和逐件复核成本。"
    parameters = {"technology":{"type":"string","required":True,"maxLength":100},
                  "effect":{"type":"string","required":True,"maxLength":100},
                  "technology_terms":WORDS, "effect_terms":WORDS, "ipc_prefixes":WORDS,
                  "cpc_prefixes":WORDS, "example_limit":LIMIT}
    required_fields = ("patent_number",)
    methodology = "按同文献标题或摘要双轴命中、双语扩展双轴命中、分类与至少单轴命中分轮复核。"

    async def execute(self, storage, technology, effect, technology_terms=None, effect_terms=None,
                      ipc_prefixes=None, cpc_prefixes=None, example_limit=8):
        axes = [_axis(technology, technology_terms or []), _axis(effect, effect_terms or [])]
        patterns = [_patterns(axis) for axis in axes]
        prefixes = {field:[term.replace(" ","").upper() for term in _terms(values or [])]
                    for field,values in (("ipc", ipc_prefixes), ("cpc_codes", cpc_prefixes))}
        active = {field: tuple(values) for field, values in prefixes.items() if values}
        rounds = [dict(stage=stage, hits=0, new=0, overlap=0, missing_family=0, candidates=[])
                  for stage in ("original","expanded","classification")]
        families = [set() for _ in rounds]
        total_missing = unique_hits = missing_title = missing_abstract = single_axis_leads = 0
        reviewed = 0
        for row in _review_documents(storage):
            reviewed += 1
            fields = _review_fields(row)
            missing_title += not any(key == "title" or key.startswith("localized_titles_json[") for key in fields)
            missing_abstract += not any(key == "abstract" or key.startswith("localized_abstracts_json[") for key in fields)
            left_level = _match_level(patterns[0], fields)
            if not left_level and not active:
                continue
            right_level = _match_level(patterns[1], fields)
            if not (left_level or right_level):
                continue
            matched_codes = [{"scheme":"IPC" if field=="ipc" else "CPC", "code":code}
                             for field, prefix in active.items() for code in _codes(getattr(row,field,""))
                             if code.replace(" ","").upper().startswith(prefix)]
            match = [left_level == right_level == 2, bool(left_level and right_level), bool(matched_codes)]
            if not any(match):
                continue
            unique_hits += 1
            single_axis_leads += match[2] and not match[1]
            family = _text(getattr(row,"family_id","")).strip()
            total_missing += not family
            number = _text(row.patent_number)
            details = None
            for index, hit in enumerate(match):
                if not hit:
                    continue
                result = rounds[index]
                result["hits"] += 1
                overlap = any(match[:index])
                result["overlap"] += overlap
                result["new"] += not overlap
                result["missing_family"] += not family
                if family:
                    families[index].add(family)
                candidates = result["candidates"]
                if len(candidates) == example_limit:
                    if (overlap, number) >= _candidate_rank(candidates[-1]):
                        continue
                    candidates.pop()
                if details is None:
                    details = [_hits(axis, fields) for axis in patterns]
                left, right = details
                candidates.append(dict(publication=number, family=family,
                    technology_hits=left[:1] if index==0 else left, effect_hits=right[:1] if index==0 else right,
                    classifications=matched_codes if index==2 else [], level="text_both" if left and right else "single_axis_lead",
                    new=not overlap))
                candidates.sort(key=_candidate_rank)
        prior = set()
        for result, group in zip(rounds, families):
            result.update(known_families=len(group), new_families=len(group-prior),
                          truncated=result["hits"]>len(result["candidates"]))
            prior.update(group)
        return GenericAnalysisResult(result_type="gap_counterevidence", data=rounds,
            technology_terms=axes[0], effect_terms=axes[1], class_prefixes=prefixes, reviewed_records=reviewed,
            unique_hits=unique_hits, known_families=len(prior), missing_family=total_missing,
            missing_title=missing_title, missing_abstract=missing_abstract, has_expansions=any(len(axis)>1 for axis in axes),
            single_axis_leads=single_axis_leads,
            summary=(f"当前范围共 {reviewed} 件，原词双轴命中 {rounds[0]['hits']} 件，同义及双语扩展新增 "
                     f"{rounds[1]['new']} 件，分类线索再新增 {rounds[2]['new']} 件。去重后共 {unique_hits} 件待复核，"
                     f"其中 {single_axis_leads} 件仅有单侧文本与分类支持。"),
            warnings=["零命中受语料覆盖和检索式限制，不能据此判断市场空白、新颖性或自由实施。"])


tool_registry.register(TrendReview())
tool_registry.register(GapReview())
