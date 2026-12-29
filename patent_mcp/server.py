"""MCP Server: registers all PatentAgent tools as MCP tools.

Uses the low-level mcp.server.Server class for full control over tool
listing and execution. Supports stdio transport (Claude Code, VS Code)
and HTTP transport (remote clients).
"""

from contextlib import asynccontextmanager, closing
import asyncio
import json
import hmac
import ipaddress
import logging
import sys

from jsonschema import Draft202012Validator
from mcp.server import Server  # noqa: E402 — this is the MCP SDK, not our package
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolResult,
    TextContent,
    Prompt,
    PromptArgument,
    PromptMessage,
)

from tools.base import ResourceLimitError, tool_registry
from patent_agent import __version__
from patent_mcp.adapters import tool_to_mcp_tool, result_to_mcp_content, coerce_args
from patent_mcp.data_loader import MCPDataStoreManager

# ── Logging: MCP uses stdout for transport, so ALL logs go to stderr ──
logger = logging.getLogger("patentagent.mcp")
handler = logging.StreamHandler(sys.stderr)
handler.setFormatter(logging.Formatter(
    "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
))
logger.addHandler(handler)
logger.propagate = False


# ═══════════════════════════════════════════════════════════════════
#  Server factory
# ═══════════════════════════════════════════════════════════════════

def create_server(config, *, local_stdio=False):
    """Build and wire up the MCP Server with all PatentAgent tool handlers."""
    from patent_mcp.comparison import COMPARE, compare_patents
    from patent_mcp.history import EXPORT, export_report, open_history, save_record

    @asynccontextmanager
    async def lifespan(server):
        directory = config.history_dir if local_stdio else ""
        with closing(open_history(config.input_dir, directory)) as records:
            yield records

    store_manager = MCPDataStoreManager(config)
    server = Server(
        name="patent-agent",
        lifespan=lifespan,
        version=__version__,
        instructions=(
            "PatentAgent exposes its runtime patent-analysis tool registry over MCP. "
            "Load patent data by setting "
            "MCP_INPUT_DIR to the directory containing .txt patent export files. "
            "Each analysis tool performs statistical computation and returns "
            "structured results. Charts are returned as embedded HTML resources "
            "where applicable. Use the record_id in the final text block to export reports."
        ),
    )

    # ── Trigger tool registration via side-effect imports ──
    _ensure_tools_imported()

    # ═════════════════════════════════════════════════════════════
    #  tools/list
    # ═════════════════════════════════════════════════════════════
    definitions = {tool.name: tool_to_mcp_tool(tool) for tool in tool_registry.list_tools()}
    definitions.update({COMPARE.name: COMPARE, EXPORT.name: EXPORT})
    validators = {name: Draft202012Validator(tool.inputSchema) for name, tool in definitions.items()}

    @server.list_tools()
    async def handle_list_tools():
        return list(definitions.values())

    def error(message):
        return CallToolResult(isError=True, content=[TextContent(type="text", text=message)])

    @server.call_tool(validate_input=False)
    async def handle_call_tool(name: str, arguments: dict):
        if name not in definitions:
            return error("Unknown tool. Call tools/list for available tools.")
        logger.info("tools/call: name=%s", name)
        records = server.request_context.lifespan_context
        tool = None if name in (COMPARE.name, EXPORT.name) else tool_registry.get_tool(name)
        params = coerce_args(tool, arguments) if tool else arguments
        if len(json.dumps(params, ensure_ascii=False)) > 32_000:
            return error("参数过大，请缩小输入范围。")
        issue = next(validators[name].iter_errors(params), None)
        if issue:
            path = ".".join(map(str, issue.absolute_path)) or "arguments"
            return error(f"{name}: {path} 不符合 {issue.validator} 约束，请核对 tools/list 中的参数和示例。")
        if name == EXPORT.name:
            try:
                return export_report(records, **params)
            except ValueError as exc:
                return error(str(exc))

        try:
            store = await store_manager.get_store()
        except (ResourceLimitError, TimeoutError) as exc:
            return error(str(exc) or "数据加载超时")
        except Exception as exc:
            logger.error("Failed to load data store: %s", type(exc).__name__)
            return error("Cannot load patent data. Check MCP_INPUT_DIR and the source format.")

        try:
            snapshot = None
            if tool:
                result = await tool.run(store, **params)
                limits = tool.evidence_record.get("prohibited_claims", [])
            else:
                snapshot = await asyncio.to_thread(store.snapshot)
                result = await compare_patents(store, snapshot=snapshot, **params)
                limits = result.unsupported_conclusions
            # Successful tool runs already bind provenance to the input snapshot.
            # List-valued legacy tools need a single explicit read.
            provenance = getattr(result, "provenance", None)
            if provenance is not None:
                version_id = provenance.dataset_version_id
                content_hash = provenance.dataset_content_hash
            else:
                snapshot = snapshot or await asyncio.to_thread(store.snapshot)
                version_id, content_hash = snapshot.version_id, snapshot.content_hash
        except PermissionError:
            return error("操作需要 Agent 单独审批，MCP 不能授权写入。")
        except (ResourceLimitError, TimeoutError) as exc:
            return error(str(exc) or f"工具 {name} 执行超时")
        except ValueError as exc:
            # The tool's quality gates explain why a valid call cannot run.
            return error(f"{name}: {str(exc)[:400]}")
        except Exception as exc:
            logger.error("Tool %s failed: %s", name, type(exc).__name__)
            return error(f"{name}: 执行失败，请核对数据覆盖率和参数。")

        content = await asyncio.to_thread(result_to_mcp_content, result, config.max_items_in_result)
        effective = {
            key: spec["default"] for key, spec in definitions[name].inputSchema["properties"].items()
            if "default" in spec
        }
        effective.update(params)
        summary = getattr(result, "summary", "") or (
            f"返回 {len(result)} 件文献详情" if isinstance(result, list) else "详见结构化结果"
        )
        content.append(save_record(
            records, name, effective, content[0].text, limits, summary,
            version_id=version_id, content_hash=content_hash,
        ))
        return content

    @server.list_prompts()
    async def handle_list_prompts():
        return [
            Prompt(
                name="patent_overview",
                description="Get a comprehensive overview of the patent dataset",
                arguments=[
                    PromptArgument(
                        name="aspect",
                        description="Which aspect to focus on",
                        required=False,
                    ),
                ],
            ),
            Prompt(
                name="technology_trend",
                description="Analyze technology trends over a time period",
                arguments=[
                    PromptArgument(
                        name="years",
                        description="Year range, e.g. '2018-2025'",
                        required=False,
                    ),
                ],
            ),
            Prompt(
                name="competitor_analysis",
                description="Analyze competitive landscape by applicant",
                arguments=[
                    PromptArgument(
                        name="applicants",
                        description="Applicant names separated by comma",
                        required=False,
                    ),
                ],
            ),
            Prompt(
                name="innovation_gaps",
                description="Review low-co-occurrence candidates in the Derwent abstract proxy matrix",
                arguments=[],
            ),
            Prompt(
                name="technology_hotspots",
                description="Identify technology hotspots using word clouds and burst terms",
                arguments=[],
            ),
        ]

    # ═════════════════════════════════════════════════════════════
    #  prompts/get
    # ═════════════════════════════════════════════════════════════
    @server.get_prompt()
    async def handle_get_prompt(name: str, arguments: dict | None):
        prompts_map = {
            "patent_overview": _build_overview_prompt,
            "technology_trend": _build_trend_prompt,
            "competitor_analysis": _build_competitor_prompt,
            "innovation_gaps": _build_gaps_prompt,
            "technology_hotspots": _build_hotspots_prompt,
        }
        builder = prompts_map.get(name)
        if not builder:
            raise ValueError(f"Unknown prompt: {name}")
        return builder(arguments or {})

    return server, store_manager


# ═══════════════════════════════════════════════════════════════════
#  Transport runners
# ═══════════════════════════════════════════════════════════════════

async def run_stdio(config):
    """Run the MCP server over stdio transport (for Claude Code, VS Code, etc.)."""
    server, store_manager = create_server(config, local_stdio=True)
    logger.info("Starting PatentAgent MCP server via stdio")

    async with stdio_server() as (read_stream, write_stream):
        init_opts = server.create_initialization_options()
        await server.run(
            read_stream=read_stream,
            write_stream=write_stream,
            initialization_options=init_opts,
            raise_exceptions=False,
        )


async def run_http(config):
    """Run the MCP server over HTTP transport (for remote clients)."""
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    if not _is_loopback_bind(config.http_host) and not config.auth_token:
        raise RuntimeError(
            "MCP HTTP 绑定到非回环地址时必须设置 MCP_AUTH_TOKEN"
        )

    server, store_manager = create_server(config)
    manager = StreamableHTTPSessionManager(
        app=server, stateless=False, json_response=True, session_idle_timeout=1800,
    )

    logger.info(
        "Starting PatentAgent MCP server via HTTP on %s:%d",
        config.http_host, config.http_port,
    )

    app = manager.handle_request
    if config.auth_token:
        app = _BearerAuthMiddleware(app, config.auth_token)
    # Use uvicorn to serve the ASGI app
    import uvicorn
    uvicorn_config = uvicorn.Config(
        app,
        lifespan="off",
        host=config.http_host,
        port=config.http_port,
        log_level=config.log_level.lower(),
    )
    uvicorn_server = uvicorn.Server(uvicorn_config)
    async with manager.run():
        await uvicorn_server.serve()


# ═══════════════════════════════════════════════════════════════════
#  Internal helpers
# ═══════════════════════════════════════════════════════════════════

_tools_imported = False


def _is_loopback_bind(host: str) -> bool:
    normalized = host.strip().strip("[]").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


class _BearerAuthMiddleware:
    """Small ASGI guard used only by the optional MCP HTTP transport."""

    def __init__(self, app, token: str):
        self.app = app
        self.expected = f"Bearer {token}".encode("utf-8")

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http":
            headers = {key.lower(): value for key, value in scope.get("headers", [])}
            supplied = headers.get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                body = b'{"detail":"MCP authentication required"}'
                await send({
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                        (b"www-authenticate", b"Bearer"),
                    ],
                })
                await send({"type": "http.response.body", "body": body})
                return
        await self.app(scope, receive, send)


def _ensure_tools_imported() -> None:
    """Import all tool modules to trigger tool_registry.register() calls."""
    global _tools_imported
    if _tools_imported:
        return
    # These imports trigger the register() calls at module level
    import tools.trend_tool        # noqa: F401
    import tools.lifecycle_tool    # noqa: F401
    import tools.ipc_tool          # noqa: F401
    import tools.nlp_tool          # noqa: F401
    import tools.network_tool      # noqa: F401
    import tools.country_tool      # noqa: F401
    import tools.roadmap_tool      # noqa: F401
    import tools.dataset_tool      # noqa: F401
    import tools.search_tool       # noqa: F401
    import tools.tech_matrix_tool  # noqa: F401
    import tools.clustering_tool   # noqa: F401
    import tools.valuation_tool    # noqa: F401
    _tools_imported = True


# ═══════════════════════════════════════════════════════════════════
#  Prompt builders
# ═══════════════════════════════════════════════════════════════════

def _build_overview_prompt(args: dict):
    aspect = args.get("aspect", "all")
    return {
        "messages": [
            PromptMessage(
                role="user",
                content=TextContent(
                    type="text",
                    text=(
                        f"I want a comprehensive overview of the patent dataset"
                        f"{' focused on ' + aspect if aspect != 'all' else ''}. "
                        f"Please:\n"
                        f"1. First call get_dataset_summary\n"
                        f"2. Then call analyze_patent_trend\n"
                        f"3. Then call analyze_ipc_distribution\n"
                        f"4. Then call generate_wordcloud\n"
                        f"5. Finally synthesize findings into a structured overview"
                    ),
                ),
            ),
        ],
    }


def _build_trend_prompt(args: dict):
    years = args.get("years", "")
    return {
        "messages": [
            PromptMessage(
                role="user",
                content=TextContent(
                    type="text",
                    text=(
                        f"I want to analyze technology trends"
                        f"{' for ' + years if years else ''}. "
                        f"Please:\n"
                        f"1. Call analyze_patent_trend with appropriate year filters\n"
                        f"2. Call analyze_lifecycle to understand technology maturity\n"
                        f"3. Call analyze_burst_terms to find emerging technologies\n"
                        f"4. Synthesize findings"
                    ),
                ),
            ),
        ],
    }


def _build_competitor_prompt(args: dict):
    applicants = args.get("applicants", "")
    return {
        "messages": [
            PromptMessage(
                role="user",
                content=TextContent(
                    type="text",
                    text=(
                        f"I want to analyze the competitive landscape"
                        f"{' for ' + applicants if applicants else ''}. "
                        f"Please:\n"
                        f"1. Call get_dataset_summary to understand the data\n"
                        f"2. Call analyze_patent_trend with applicant_filters\n"
                        f"3. Call analyze_ipc_distribution to see technology coverage\n"
                        f"4. Call analyze_co_network to map collaborations\n"
                        f"5. Call analyze_patent_valuation for top assignees\n"
                        f"6. Call analyze_tech_matrix to find their technology focus\n"
                        f"7. Synthesize into competitive analysis"
                    ),
                ),
            ),
        ],
    }


def _build_gaps_prompt(args: dict):
    _ = args
    return {
        "messages": [
            PromptMessage(
                role="user",
                content=TextContent(
                    type="text",
                    text=(
                        "I want to find innovation opportunities in the patent landscape. "
                        "Please:\n"
                        "1. Call analyze_tech_matrix to build the tech-effect matrix\n"
                        "2. Call analyze_clustering to identify technology themes\n"
                        "3. Cross-reference gaps from the matrix with emerging keywords\n"
                        "4. Recommend specific innovation directions based on the data"
                    ),
                ),
            ),
        ],
    }


def _build_hotspots_prompt(args: dict):
    _ = args
    return {
        "messages": [
            PromptMessage(
                role="user",
                content=TextContent(
                    type="text",
                    text=(
                        "I want to identify technology hotspots in the patent dataset. "
                        "Please:\n"
                        "1. Call generate_wordcloud to see high-frequency keywords\n"
                        "2. Call analyze_burst_terms to find rapidly emerging terms\n"
                        "3. Call analyze_yearly_keywords to track keyword evolution\n"
                        "4. Call analyze_ipc_distribution for technology area distribution\n"
                        "5. Synthesize findings into a hotspot report"
                    ),
                ),
            ),
        ],
    }
