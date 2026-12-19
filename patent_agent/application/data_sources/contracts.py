from datetime import date
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from engine.adapters.common import normalized_document_number, split_publication_number

Operation = Literal["search", "detail", "bulk"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Strict):
    _token: str = PrivateAttr(default="")
    name: str = Field(min_length=1, max_length=80)
    kind: Literal[
        "rest", "serpapi", "epo", "mcp", "local_mcp", "library", "bigquery", "patsnap"
    ]
    project: str = Field(default="", pattern=r"^([a-z][a-z0-9-]{4,28}[a-z0-9])?$")
    max_bytes: int = Field(default=0, ge=0, le=10**15)
    endpoint: str = Field(default="", max_length=512)
    credential: str = Field(default="", pattern=r"^([A-Z][A-Z0-9_]{0,45})?$")
    operation: Operation = "search"
    method: Literal["GET", "POST"] = "GET"
    tool: str = Field(default="", max_length=120)
    tool_hash: str = Field(default="", pattern=r"^([a-f0-9]{64})?$")
    quota_pool: str = Field(default="", pattern=r"^[A-Za-z0-9_.-]{0,64}$")
    items: str = "items"
    next_cursor: str = "next"
    mapping: dict[str, str] = Field(
        default_factory=lambda: {
            "patent_number": "pub",
            "title": "name",
            "abstract": "summary",
            "publication_date": "publication_date",
        }
    )
    params: dict[str, str] = Field(
        default_factory=lambda: {
            "q": "query",
            "country": "region",
            "cursor": "cursor",
            "limit": "limit",
            "from": "start",
            "to_exclusive": "end",
        }
    )
    priority: int = Field(default=10, ge=0, le=999)
    retries: int = Field(default=0, ge=0, le=3)
    cost: int | None = Field(default=None, ge=0, le=10**8)
    daily: int = Field(default=0, ge=0, le=10**10)
    monthly: int = Field(default=0, ge=0, le=10**11)
    retain: bool = False

    @model_validator(mode="after")
    def check(self):
        if self.kind == "bigquery" and (
            not self.project or not self.max_bytes or not self.cost
        ):
            raise ValueError("BigQuery 需要项目 ID、扫描上限和正数费用上界")
        if self.kind == "patsnap" and self.operation != "detail":
            raise ValueError("智慧芽 D009 模板用于按号补全")
        if self.kind in ("rest", "mcp"):
            u = urlsplit(self.endpoint)
            if (
                u.scheme != "https"
                or not u.hostname
                or u.port not in (443, None)
                or u.username is not None
                or u.query
                or u.fragment
                or "\\" in self.endpoint
            ):
                raise ValueError("请使用不含凭据或查询参数的 HTTPS 地址")
        elif self.kind != "local_mcp" and self.endpoint:
            raise ValueError("内置来源不接受自定义地址")
        if self.kind in ("rest", "mcp", "local_mcp"):
            if self.kind == "local_mcp" and not self.endpoint:
                raise ValueError("请选择可信目录版本")
            if (
                not self.mapping.get("patent_number")
                or "query" not in self.params.values()
            ):
                raise ValueError("必须映射公开号与查询参数")
            if set(self.params.values()) - {
                "query",
                "region",
                "cursor",
                "limit",
                "start",
                "end",
            }:
                raise ValueError("未知参数变量")
            if len(self.params) > 30 or len(self.mapping) > 40:
                raise ValueError("映射超限")
        if self.kind == "epo" and self.operation != "search":
            raise ValueError("EPO 仅支持 CQL 检索")
        if self.kind == "serpapi" and self.operation == "bulk":
            raise ValueError("SerpApi 未验证批量能力")
        if self.kind == "library" and self.cost != 0:
            raise ValueError("本地数据源费用应为 0")
        return self


class Job(Strict):
    name: str = Field(min_length=1, max_length=80)
    operation: Operation = "search"
    query: str = Field(default="", max_length=2048)
    region: str = Field(default="CN", pattern="^([A-Z]{2})?$")
    start: date | None = None
    end: date | None = None
    sources: list[str] = Field(min_length=1, max_length=16)
    budget: int = Field(default=0, ge=0, le=10**10)
    limit: int = Field(default=100, ge=1, le=10000)
    interval_hours: int = Field(default=0, ge=0, le=8760)
    fallback: list[
        Literal["limit", "auth", "network", "server", "budget", "schema"]
    ] = Field(default_factory=lambda: ["limit", "network", "server", "budget"])

    @model_validator(mode="after")
    def check(self):
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("重复来源")
        if self.operation == "bulk" and not (self.region and self.start and self.end):
            raise ValueError("批量任务必须提供国家、开始日和截止日")
        if self.operation == "bulk" and (
            (self.end - self.start).days > 3660 or self.end.year > 9998
        ):
            raise ValueError("单个回填区间最多十年")
        if self.operation != "bulk" and not self.query:
            raise ValueError("请输入检索式或公开号")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("截止日不包含在区间内，必须晚于开始日")
        if self.operation == "detail":
            self.query = normalized_document_number(self.query)
            if not split_publication_number(self.query)[2] or not any(
                c.isdigit() for c in self.query
            ):
                raise ValueError("请输入带文献种类的公开号")
            if self.region and not self.query.startswith(self.region):
                raise ValueError("国家与公开号不匹配")
        return self
