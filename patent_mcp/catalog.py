"""MCP-only selection hints and examples. Do not modify shared registry definitions."""

from copy import deepcopy
import json

HINTS = {
    "get_dataset_summary": ("先查规模和覆盖率，找文献用 search_patents", {}),
    "analyze_patent_trend": ("查看单一口径时间序列，检验方向改用 audit_trend_robustness", {"chart_type": "yearly"}),
    "audit_trend_robustness": ("比较计数单位和剔除尾年的方向，端点无观察不判增减；普通计数用 analyze_patent_trend", {"year_start": 2018, "year_end": 2022}),
    "analyze_lifecycle": ("拟合累积曲线，原始年度计数用 analyze_patent_trend", {}),
    "analyze_ipc_distribution": ("统计 IPC 分类，技术与功效共现用 analyze_tech_matrix", {"count_mode": "unique_patents"}),
    "generate_wordcloud": ("看总体词频，逐年用 analyze_yearly_keywords", {"text_source": "title"}),
    "analyze_burst_terms": ("找近期增长词，总频次用 generate_wordcloud", {}),
    "analyze_yearly_keywords": ("看各年高频词，增长排名用 analyze_burst_terms", {"text_source": "abstract"}),
    "analyze_co_network": ("分析共同申请关系，文献引证用 analyze_citation_network", {}),
    "analyze_country_distribution": ("按公开地域统计，同族布局用 analyze_family_geography", {}),
    "analyze_tech_roadmap": ("按年追踪代表文献与路线，主题分组用 analyze_clustering", {"top_n_per_year": 3}),
    "search_patents": ("自然语言找候选文献，已知公开号用 read_patent_details", {"query": "battery"}),
    "read_patent_details": ("按公开号读取原文，横向对比用 compare_patents", {"patent_numbers": ["US123A1"]}),
    "analyze_tech_matrix": ("生成技术功效候选组合，查反例用 search_gap_counterevidence", {"top_n": 20}),
    "analyze_clustering": ("按文本相似性分组，按分类号用 analyze_ipc_distribution", {"n_clusters": 4}),
    "analyze_patent_valuation": ("多指标筛选排序，引证关系用 analyze_citation_network", {"top_n": 10}),
    "analyze_competitor_evolution": ("看竞争者技术重心变化，静态主体排名用 analyze_entity_portfolio", {"top_n": 5}),
    "search_gap_counterevidence": ("核查一个候选组合的反例，发现候选用 analyze_tech_matrix；无命中不证明空白", {"technology": "battery", "effect": "cooling"}),
    "analyze_entity_portfolio": ("分析主体组合与排名，整体集中度用 analyze_concentration", {"entity_type": "applicant", "metric": "publications"}),
    "analyze_concentration": ("评估分布集中度，单主体构成用 analyze_entity_portfolio", {"dimension": "ipc"}),
    "analyze_citation_network": ("区分内部及外部引用，申请人合作用 analyze_co_network", {"top_n": 10}),
    "analyze_family_geography": ("区分同族、优先权和布局地域，简单地域分布用 analyze_country_distribution", {"top_n": 10}),
    "audit_search_strategy": ("比较多组检索式的增量与已知文献找回情况，单次查询用 search_patents", {"strategies": [{"query": "cell"}, {"query": "battery"}]}),
    "analyze_legal_status": ("看来源时点的状态及事件，跨版本变化用 monitor_patent_changes", {"top_n": 10}),
    "monitor_patent_changes": ("只读比较既有策略基线，创建或更新须在 Agent 单独审批；多策略比较用 audit_search_strategy", {"strategy_id": "battery", "strategy_version": 1, "query": "battery"}),
    "analyze_claim_elements": ("拆分权利要求依赖与要素，文献间对比用 compare_patents", {"patent_numbers": ["US123A1"]}),
}

LABELS = {
    "date_basis": "年度归属依据，依次可选公开、申请、优先权或授权日期",
    "count_unit": "按公开文献、申请或真实同族去重计数",
    "year_start": "起始年份（含），省略则沿用范围或最早可用年份",
    "year_end": "结束年份（含），省略则沿用范围或最晚可用年份",
    "ipc_filter": "限定 IPC 分类前缀列表，如 H01M",
    "applicant_filter": "筛选申请人名称关键词",
    "example_limit": "返回的样例数量上限，不限制总统计量",
    "top_n": "展示排名靠前的结果条数上限",
    "top_k": "每次检索保留的候选文献数上限",
    "query": "自然语言词法查询，如 battery",
    "ipc_prefixes": "IPC 分类号前缀列表，如 H01M",
    "cpc_prefixes": "CPC 分类号前缀列表，如 Y02E",
    "cpc_filter": "限定 CPC 分类号列表",
    "synonym_expansion": "是否启用同义词扩展",
    "patent_numbers": "指定完整公开号列表，省略时分析范围内全部记录",
    "technology": "待核查的技术概念", "effect": "期望的功效概念",
    "technology_terms": "扩展技术检索的补充词", "effect_terms": "扩展功效检索的补充词",
    "entity_type": "选择申请人、受让人、所有人或发明人角色",
    "metric": "主体排名依据，按公开量、同族、授权或引证统计",
    "group_by_parent": "是否按已审阅的母公司关系合并",
    "reviewed_parent_map": "映射对象列表，提供 entity_id 或 canonical_name、parent_name 及 reviewed=true",
    "dimension": "按申请人、IPC 或公开局计算集中度",
    "count_mode": "计算份额时采用的计数单位",
    "bootstrap_samples": "重抽样次数，0 跳过抽样",
    "strategies": "按比较顺序传入检索策略，每项含非空 query，可附 name、ipc_filter、applicant_filter 和 year_range 两端年份",
    "known_patent_numbers": "作为找回率参照的已知公开号",
    "review_labels": "人工标注列表，每项含 patent_number 和布尔值 relevant",
    "random_audit_sample_size": "随机抽查的候选记录数，0 不抽样",
    "strategy_id": "已批准策略的稳定标识",
    "strategy_version": "策略版本号，修改查询定义须递增",
    "update_baseline": "MCP 仅允许 false，基线写入必须经 Agent 审批",
    "notification_policy": "对全部变化或仅满足阈值的变化提示",
    "minimum_event_count": "阈值模式下触发提示所需的最少事件数",
    "product_features": "逐项查找字面匹配的产品特征词",
    "applicant_names": "限定申请人名称", "inventor_names": "限定发明人名称",
    "applicant_entity_ids": "限定申请人实体编号", "inventor_entity_ids": "限定发明人实体编号",
    "jurisdictions": "限定司法辖区代码列表", "text_query": "预先过滤范围的文本条件",
    "family_deduplication": "不去重或按简单同族、INPADOC 同族去重",
}


def schema_and_hint(tool):
    props = deepcopy(tool.effective_parameters)
    required = [k for k, v in props.items() if v.pop("required", False)]
    for collection in (props, props.get("scope", {}).get("properties", {})):
        for key, spec in collection.items():
            if key in LABELS:
                spec.setdefault("description", LABELS[key])
    if "scope" in props:
        props["scope"]["additionalProperties"] = False
        props["scope"]["properties"]["patent_numbers"]["description"] = "预先限定公开号列表"
    if "update_baseline" in props:
        props["update_baseline"]["const"] = False
    hint, example = HINTS[tool.name]
    schema = {"type": "object", "properties": props, "required": required,
              "additionalProperties": False, "examples": [example]}
    return schema, (
        f"选用: {hint}。只读分析，返回结果和记录编号，长结果可能截断。\n"
        f"返回: {', '.join(tool.returned_fields)}\n示例: {json.dumps(example, ensure_ascii=False)}"
    )
