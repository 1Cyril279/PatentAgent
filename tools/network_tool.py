"""Tool: 合作网络与关联分析"""

from tools.base import Tool, tool_registry
from storage.datastore import PatentDataStore
from engine import network_analysis
from models.analysis_results import CoOccurrenceResult


class NetworkTool(Tool):
    name = "analyze_co_network"
    description = (
        "分析申请人/专利权人之间的合作网络，生成交互式网络图。"
        "适用于用户询问'合作关系'、'合作网络'、'共同申请'、'产学研'等关键词。"
    )
    required_fields = ("applicants",)
    methodology = "同一专利的多申请人共现网络；使用可逆的确定性格式/公司后缀规范化，不做模糊实体合并。"
    evidence_level = "descriptive_network"

    async def execute(self, storage: PatentDataStore) -> CoOccurrenceResult:
        columns = (df.get("applicant_canonical_names", df["applicants"])
                   for df in storage.iter_batches(["applicants", "applicant_canonical_names"]))
        result, multi, total = network_analysis.aggregate_co_occurrence(columns)
        if not result.edges:
            pct = multi / max(1, total) * 100
            result.warnings.append(
                f"仅 {multi:,} 件（{pct:.1f}%）记录含多个申请人，合作网络证据不足。"
            )
        return result


tool_registry.register(NetworkTool())
