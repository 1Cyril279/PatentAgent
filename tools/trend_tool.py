"""Tool: 专利公开趋势分析"""

from tools.base import Tool, tool_registry
from tools.runtime import checkpoint, phase
from storage.datastore import PatentDataStore
from engine import trend
from models.analysis_results import MonthlyTrendResult


class TrendTool(Tool):
    name = "analyze_patent_trend"
    description = (
        "按公开日、申请日、优先权日或授权日生成月度或年度趋势。"
        "公开文献数、申请数和专利族数是不同单位；按申请日统计申请数时选择 filing 和 applications。"
    )
    parameters = {
        "date_basis": {"type":"string","enum":["publication","filing","priority","grant"],"default":"publication"},
        "count_unit": {"type":"string","enum":["publications","applications","families"],"default":"publications"},
        "chart_type": {
            "type": "string",
            "enum": ["monthly", "yearly"],
            "description": "图表类型: monthly=月度趋势, yearly=年度趋势。默认 monthly。",
            "default": "monthly",
        },
        "year_start": {
            "type": "integer",
            "description": "起始年份，不填则从最早年份开始",
        },
        "year_end": {
            "type": "integer",
            "description": "结束年份，不填则到最晚年",
        },
        "ipc_filter": {
            "type": "array",
            "items": {"type": "string"},
            "description": "IPC分类号过滤，如['H01M', 'H02J']",
        },
        "applicant_filter": {
            "type": "string",
            "description": "申请人名称关键词过滤",
        },
    }
    required_fields = ("patent_number",)
    optional_fields = ("ipc", "applicants")
    methodology = "按指定日期和计数单位聚合；尾年月份不完整时不解释为技术衰退。"
    evidence_level = "descriptive_statistics"

    async def execute(self, storage: PatentDataStore,
                      chart_type: str = "monthly",
                      year_start: int = None,
                      year_end: int = None,
                      ipc_filter: list[str] = None,
                      applicant_filter: str = None,
                      date_basis: str = "publication", count_unit: str = "publications") -> MonthlyTrendResult:
        df, _members, semantics = trend.select_trend_population(storage, date_basis=date_basis, count_unit=count_unit,
            year_start=year_start, year_end=year_end, ipc_filter=ipc_filter,
            applicant_filter=applicant_filter, chart_type=chart_type,
            include_members=False, phase=phase, checkpoint=checkpoint)
        if chart_type == "yearly":
            result = trend.compute_yearly_trend(df)
        else:
            result = trend.compute_monthly_trend(df)
        result.summary = (
            f"按 {date_basis} 日期、{count_unit} 单位生成 {chart_type} 趋势，共 {len(result.data)} 个时间点，"
            f"筛选后 {len(df):,} 件记录。"
        )
        result.result_metadata.update({
            "population_after_filters": len(df),
            **semantics,
        })
        if date_basis != "publication":
            result.warnings.append("非公开日期趋势按所选日期过滤；缺少真实分组 ID 或日期的单位已排除。")
            return result
        time_audit, warnings = trend.audit_publication_time_coverage(
            df, storage.data_as_of(),
        )
        result.result_metadata["time_coverage"] = time_audit
        result.warnings.extend(warnings)
        return result


tool_registry.register(TrendTool())
