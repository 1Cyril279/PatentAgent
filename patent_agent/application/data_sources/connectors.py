"""Read-only sources. Credentials for custom endpoints are bound to deployment-approved URLs."""

import asyncio
import hashlib
import ipaddress
import json
import os
import socket
from contextlib import AsyncExitStack

import httpx

from engine.adapters.common import (
    iso_date,
    normalized_document_number,
    split_publication_number,
)
from models.patent import (
    DataSource,
    FieldProvenance,
    LocalizedText,
    PatentRecord,
    RecordProvenance,
)
from patent_agent.application.acquisitions import OPSClient, _acquisition_logging

from . import catalog


class Failure(Exception):
    def __init__(self, code, wait=0):
        super().__init__(code)
        self.code, self.wait = code, wait


def secret(s):
    if s._token:
        return s._token
    if not s.credential:
        return ""
    prefix = "PATENT_SOURCE_" + s.credential
    target = (
        s.kind
        if s.kind in ("serpapi", "patsnap")
        else ("bigquery:" + s.project if s.kind == "bigquery" else s.endpoint)
    )
    if (
        not target
        or os.getenv(prefix + "_TARGET") != target
        or not os.getenv(prefix + "_TOKEN")
    ):
        raise Failure("auth")
    return os.environ[prefix + "_TOKEN"]


def path(value, key):
    if key in ("$", ""):
        return value
    for part in key.removeprefix("$.").removesuffix("[*]").split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def record(row, mapping, source, job):
    fields = {k: path(row, v) for k, v in mapping.items()}
    number = normalized_document_number(fields.get("patent_number"))
    country, serial, kind = split_publication_number(number)
    if not country or not kind or not any(c.isdigit() for c in serial):
        raise Failure("schema")
    if (
        job.region
        and country != job.region
        or job.operation == "detail"
        and job.query != number
    ):
        raise Failure("schema")
    pub = iso_date(fields.get("publication_date"))
    if (
        job.start
        and (not pub or pub < str(job.start))
        or job.end
        and (not pub or pub >= str(job.end))
    ):
        raise Failure("schema")
    values = {}
    for key in (
        "abstract",
        "title",
        "description",
        "family_id",
        "application_number",
        "legal_status",
        "legal_status_as_of",
        "filing_date",
        "priority_date",
    ):
        values[key] = str(fields.get(key) or "")
    for key in (
        "applicants",
        "inventors",
        "ipc_codes",
        "cpc_codes",
        "family_members",
        "forward_citations",
        "backward_citations",
    ):
        v = fields.get(key)
        values[key] = v if isinstance(v, list) else ([str(v)] if v else [])
    claims = fields.get("raw_claims")
    if claims and isinstance(claims, str):
        values["raw_claims"] = [LocalizedText(text=claims)]
    return PatentRecord(
        patent_number=number,
        normalized_patent_number=number,
        jurisdiction=country,
        kind_code=kind,
        publication_date=pub,
        provenance=RecordProvenance(
            source=DataSource(adapter=source.kind, source_name=source.name),
            source_record_id=number,
            raw_record_hash=hashlib.sha256(
                json.dumps(row, sort_keys=True).encode()
            ).hexdigest(),
        ),
        field_provenance=[
            FieldProvenance(
                field_name=k,
                source=source.name,
                source_record_id=number,
                source_path=mapping[k],
            )
            for k, v in fields.items()
            if v
        ],
        **values,
    )


def mapped(data, s, j):
    rows = path(data, s.items)
    if isinstance(rows, dict) and j.operation == "detail":
        rows = [rows]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise Failure("schema")
    cursor = path(data, s.next_cursor) if s.next_cursor else None
    if cursor is not None and not isinstance(cursor, (int, str)):
        raise Failure("schema")
    return [record(row, s.mapping, s, j) for row in rows], str(
        cursor
    ) if cursor is not None else ""


class Pinned(httpx.AsyncHTTPTransport):
    """Resolve once per request, verify public addresses, preserve TLS hostname."""

    def __init__(self, endpoint):
        super().__init__(trust_env=False, retries=0)
        self.host = httpx.URL(endpoint).host

    async def handle_async_request(self, request):
        if (
            request.url.host != self.host
            or request.url.scheme != "https"
            or request.url.port not in (None, 443)
        ):
            raise Failure("auth")
        addresses = await asyncio.to_thread(
            socket.getaddrinfo, self.host, 443, type=socket.SOCK_STREAM
        )
        ips = [ipaddress.ip_address(a[4][0]) for a in addresses]
        if not ips or any(not ip.is_global or ip.is_multicast for ip in ips):
            raise Failure("auth")
        request.url = request.url.copy_with(host=addresses[0][4][0])
        request.extensions["sni_hostname"] = self.host
        request.headers["accept-encoding"] = "identity"
        return await super().handle_async_request(request)


async def remote(s, params, installed, discover=False):
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    async with AsyncExitStack() as stack:
        token = secret(s)
        if s.kind == "local_mcp":
            null = stack.enter_context(open(os.devnull, "w"))  # noqa: ASYNC230, SIM115 - stack closes this device
            streams = await stack.enter_async_context(
                stdio_client(catalog.launch(s.endpoint, installed, token), errlog=null)
            )
        else:
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    transport=Pinned(s.endpoint),
                    follow_redirects=False,
                    trust_env=False,
                    headers={"Authorization": "Bearer " + token} if token else {},
                )
            )
            streams = await stack.enter_async_context(
                streamable_http_client(s.endpoint, http_client=client)
            )
        session = await stack.enter_async_context(ClientSession(*streams[:2]))
        await session.initialize()
        tools = []
        cursor = None
        for _ in range(10):
            page = await session.list_tools(cursor=cursor)
            for t in page.tools:
                shape = json.dumps(
                    [t.inputSchema, getattr(t, "outputSchema", None)], sort_keys=True
                )
                tools.append(
                    {
                        "name": t.name,
                        "schema": t.inputSchema,
                        "hash": hashlib.sha256(shape.encode()).hexdigest(),
                    }
                )
            cursor = page.nextCursor
            if not cursor:
                break
        if discover:
            return tools
        if not s.tool_hash or not any(
            t["name"] == s.tool and t["hash"] == s.tool_hash for t in tools
        ):
            raise Failure("schema")
        result = await session.call_tool(s.tool, params)
        if result.isError:
            raise Failure("server")
        if result.structuredContent is not None:
            return result.structuredContent
        return json.loads(result.content[0].text)


async def http_json(endpoint, method, params, token):
    headers = {"Authorization": "Bearer " + token} if token else {}
    async with httpx.AsyncClient(
        transport=Pinned(endpoint), follow_redirects=False, trust_env=False, timeout=20
    ) as client:
        options = {"json": params} if method == "POST" else {"params": params}
        async with client.stream(method, endpoint, headers=headers, **options) as res:
            if res.status_code == 429:
                wait = res.headers.get("retry-after", "60")
                raise Failure("limit", int(wait) if wait.isdigit() else 60)
            if res.status_code in (401, 403):
                raise Failure("auth")
            if res.status_code >= 500:
                raise Failure("server")
            if (
                res.status_code != 200
                or res.headers.get("content-encoding", "identity") != "identity"
            ):
                raise Failure("schema")
            raw = bytearray()
            async for chunk in res.aiter_raw():
                if len(raw) + len(chunk) > 8 * 1024 * 1024:
                    raise Failure("schema")
                raw.extend(chunk)
            return json.loads(raw)


async def patsnap(s, j):
    token = secret(s)
    if not token:
        raise Failure("auth")
    params = {
        "pn": j.query,
        "query_text": "PN:" + j.query,
        "lang": "cn",
        "collapse_type": "ALL",
        "collapse_by": [{"field": "AUTHORITY", "order": "CN,US,EP,WO"}],
        "replace_by_related": 0,
    }
    data = await http_json(
        "https://connect.zhihuiya.com/search/patent/query-search-patent-detail",
        "POST",
        params,
        token,
    )
    row = data["data"]["patent_detail"]

    def localized(name, field="text"):
        return [
            LocalizedText(language=x.get("lang", "und").lower(), text=x[field])
            for x in row.get(name, [])
            if x.get(field) and not x.get("pn_related")
        ]

    def preferred(values):
        return next(
            (v.text for v in values if v.language in ("zh", "cn")),
            values[0].text if values else "",
        )

    item = record(row, {"patent_number": "pn", "publication_date": "pbdt"}, s, j)
    item.localized_titles = localized("title")
    item.title = preferred(item.localized_titles)
    item.localized_abstracts = localized("abstracts")
    item.abstract = preferred(item.localized_abstracts)
    item.description = preferred(localized("description"))
    item.raw_claims = localized("claims", "claim_text")
    return [item], ""


async def serp(s, j, cursor):
    key = secret(s)
    if not key:
        raise Failure("auth")
    detail = j.operation == "detail"
    if detail:
        params = {
            "engine": "google_patents_details",
            "patent_id": "patent/" + j.query + "/en",
        }
    else:
        params = {"engine": "google_patents", "q": j.query, "page": int(cursor or 1)}
        if j.region:
            params["country"] = j.region
    data = await http_json(
        "https://serpapi.com/search.json", "GET", dict(params, api_key=key), ""
    )
    if data.get("error"):
        raise Failure("server")
    rows = [data] if detail else data.get("organic_results")
    if not isinstance(rows, list):
        raise Failure("schema")
    result = []
    for row in rows:
        number = (
            row.get("publication_number")
            or row.get("patent_id")
            or row.get("patent_number", "")
        )
        if number.startswith("patent/"):
            number = number.split("/")[1]
        result.append(
            record(
                dict(row, number=number),
                {
                    "patent_number": "number",
                    "title": "title",
                    "abstract": "abstract",
                    "publication_date": "publication_date",
                    "description": "description",
                    "raw_claims": "claims",
                    "inventors": "inventor",
                    "applicants": "assignee",
                },
                s,
                j,
            )
        )
    more = data.get("serpapi_pagination", {}).get("next") or data.get(
        "pagination", {}
    ).get("next")
    return result, str(int(cursor or 1) + 1) if more and not detail else ""


def library(container, j, cursor, size):
    """Start at the saved physical row. Expand read-ahead only for sparse hits."""
    store = container.store
    columns = [
        "patent_number", "title", "abstract", "publication_date", "description",
        "applicants", "inventors", "ipc_codes", "cpc_codes", "family_id",
    ]
    if hasattr(store, "take_rows"):
        count = store.record_count
        read = store.take_rows
    else:
        df = store.get_all()
        count = len(df)

        def read(rows, columns):
            return df.iloc[rows][[col for col in columns if col in df]]

    start = int(cursor or 0)
    if start < 0:
        raise Failure("schema")
    result = []
    width = max(1, size)
    needle = j.query.casefold()
    while start < count:
        end = min(start + width, count)
        frame = read(slice(start, end), columns=columns)
        mapping = {key: key for key in frame.columns}
        # Keep the previous null and ISO date conversion without materialising
        # every document again on each page.
        rows = json.loads(frame.to_json(orient="records", date_format="iso"))
        for i, r in enumerate(rows, start):
            num = normalized_document_number(r.get("patent_number"))
            if not num.startswith(j.region) or not split_publication_number(num)[2]:
                continue
            if j.operation == "detail":
                if j.query != num:
                    continue
            elif needle not in " ".join(str(v) for v in r.values()).casefold():
                continue
            d = iso_date(r.get("publication_date"))
            if j.start and (not d or d < str(j.start)) or j.end and (not d or d >= str(j.end)):
                continue
            result.append(record(r, mapping, SourceLibrary, j))
            if len(result) >= size:
                return result, str(i + 1) if i + 1 < count else ""
        start = end
        width = min(4096, width * 2)
    return result, ""


class SourceLibrary:
    kind = "library"
    name = "本机启动数据集"


async def fetch(container, s, j, cursor, size, installed=""):
    marker = _acquisition_logging.set(True)
    try:
        async with asyncio.timeout(45):
            if s.kind == "library":
                return await asyncio.to_thread(library, container, j, cursor, size)
            if s.kind == "epo":
                if not all(
                    os.getenv("EPO_OPS_CONSUMER_" + key) for key in ("KEY", "SECRET")
                ):
                    raise Failure("auth")
                start = int(cursor or 1)
                async with OPSClient(
                    os.environ["EPO_OPS_CONSUMER_KEY"],
                    os.environ["EPO_OPS_CONSUMER_SECRET"],
                ) as client:
                    total, rows = await client.search_page(
                        j.query, start, min(1000, start + size - 1)
                    )
                if not rows and total >= start:
                    raise Failure("schema")
                return rows, str(start + len(rows)) if total >= start + len(
                    rows
                ) else ""
            if s.kind == "serpapi":
                return await serp(s, j, cursor)
            if s.kind == "patsnap":
                return await patsnap(s, j)
            if s.kind == "bigquery":
                from .bigquery import fetch_page

                return await fetch_page(s, j, cursor, size)
            vals = {
                "query": j.query,
                "region": j.region,
                "start": str(j.start or ""),
                "end": str(j.end or ""),
                "cursor": cursor,
                "limit": size,
            }
            params = {k: vals[v] for k, v in s.params.items() if vals[v] != ""}
            if s.kind == "rest":
                data = await http_json(s.endpoint, s.method, params, secret(s))
            else:
                data = await remote(s, params, installed)
            return mapped(data, s, j)
    except Failure:
        raise
    except (httpx.HTTPError, TimeoutError, OSError):
        raise Failure("network") from None
    except Exception:  # noqa: BLE001 - never expose vendor payloads from parsing or SDK errors
        raise Failure("schema") from None
    finally:
        _acquisition_logging.reset(marker)
