"""Tool: NLP 文本分析 — 词云、词频、关键词、突发词"""

from tools.base import Tool, tool_registry
from tools.runtime import checkpoint
from storage.datastore import PatentDataStore
from engine import nlp
from models.analysis_results import WordFreqResult, BurstTermResult, YearlyKeywordsResult


def _batches(storage, columns):
    for batch in storage.iter_batches(columns):
        checkpoint()
        yield batch


class NLPWordCloudTool(Tool):
    name = "generate_wordcloud"
    description = (
        "分析专利标题或摘要中的关键词，生成词云和词频柱状图。"
        "适用于用户询问'热点'、'关键词'、'词云'、'高频词'等。"
    )
    parameters = {
        "text_source": {
            "type": "string",
            "enum": ["title", "abstract"],
            "description": "文本来源: title=标题, abstract=摘要。默认 title。",
            "default": "title",
        },
    }
    required_fields = ("title",)
    optional_fields = ("abstract",)
    methodology = "Derwent 模板清洗后按专利文档频率统计术语和高支持短语，同时公开原始词频与文档占比。"
    evidence_level = "engineering_approximation"

    async def execute(self, storage: PatentDataStore,
                      text_source: str = "title") -> WordFreqResult:
        batches = (batch[text_source].dropna() for batch in _batches(storage, [text_source])
                   if text_source in batch)
        return nlp.word_frequency_batches(batches, top_n=100)


class BurstTermTool(Tool):
    name = "analyze_burst_terms"
    description = (
        "检测近期增长词——通过平滑的近期/历史文档频率变化，"
        "识别近期快速增长的新兴技术关键词。适用于用户询问'新兴技术'、"
        "'热点方向'、'趋势变化'等。"
    )
    required_fields = ("publication_date", "title", "abstract")
    methodology = "带最小文档支持、加性平滑和时间覆盖检查的近期增长分数；不是 Kleinberg Burst。"
    evidence_level = "engineering_heuristic"

    async def execute(self, storage: PatentDataStore) -> BurstTermResult:
        def by_year():
            for batch in _batches(storage, ["year", "title", "abstract"]):
                texts = batch.title.fillna("") + " " + batch.abstract.fillna("")
                for year, group in texts.groupby(batch.year, sort=False):
                    yield int(year), group
        return nlp.burst_term_batches(by_year(), top_n=20)


class YearlyKeywordsTool(Tool):
    name = "analyze_yearly_keywords"
    description = (
        "逐年关键词对比分析，生成分组柱状图展示每年 Top 关键词的变化趋势。"
        "适用于用户询问'关键词变化'、'逐年对比'、'热点迁移'等。"
    )
    parameters = {
        "text_source": {
            "type": "string",
            "enum": ["title", "abstract"],
            "description": "文本来源。默认 title。",
            "default": "title",
        },
    }
    required_fields = ("publication_date", "title")
    optional_fields = ("abstract",)
    methodology = "按公开年份统计经过清洗的技术术语文档频率；一件专利对同一术语每年最多贡献一次。"
    evidence_level = "descriptive_statistics"

    async def execute(self, storage: PatentDataStore,
                      text_source: str = "title") -> YearlyKeywordsResult:
        return nlp.yearly_keyword_batches(_batches(storage, ["year", text_source]), text_source, top_n=10)


tool_registry.register(NLPWordCloudTool())
tool_registry.register(BurstTermTool())
tool_registry.register(YearlyKeywordsTool())
