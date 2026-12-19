"""Bound parameters only. One query job per snapshot, then results pages."""

import json
import re

from engine.adapters.google_patents import GooglePatentsExportAdapter

from .connectors import Failure, http_json, secret


def request_body(s, j, size):
    params = []
    filters = []

    def bind(name, value, kind="STRING"):
        params.append(
            {
                "name": name,
                "parameterType": {"type": kind},
                "parameterValue": {"value": str(value)},
            }
        )

    if j.region:
        filters.append("country_code=@country")
        bind("country", j.region)
    for field, op in (("start", ">="), ("end", "<")):
        value = getattr(j, field)
        if value:
            filters.append(f"publication_date {op} @date_{field}")
            bind("date_" + field, value.strftime("%Y%m%d"), "INT64")
    if j.operation == "detail":
        filters.append("REPLACE(publication_number,'-','')=@number")
        bind("number", j.query)
    elif j.query:
        filters.append("""(EXISTS(SELECT 1 FROM UNNEST(title_localized) t
          WHERE STRPOS(LOWER(t.text),LOWER(@term))>0)
          OR EXISTS(SELECT 1 FROM UNNEST(abstract_localized) a
          WHERE STRPOS(LOWER(a.text),LOWER(@term))>0))""")
        bind("term", j.query)
    bind("cap", j.limit + 1, "INT64")
    extra = ",claims_localized,description_localized" if j.operation == "detail" else ""
    query = f"""SELECT TO_JSON_STRING(STRUCT(publication_number,application_number,
          publication_date,filing_date,priority_date,title_localized,abstract_localized,
          family_id,cpc,ipc,assignee,inventor{extra})) AS payload
          FROM `patents-public-data.patents.publications`
          WHERE {" AND ".join(filters)}
          ORDER BY publication_date DESC, publication_number LIMIT @cap"""
    return {
        "query": query,
        "useLegacySql": False,
        "parameterMode": "NAMED",
        "queryParameters": params,
        "maximumBytesBilled": str(s.max_bytes),
        "maxResults": size,
        "timeoutMs": 15000,
    }


async def fetch_page(s, j, cursor, size):
    token = secret(s)
    if not token:
        raise Failure("auth")
    endpoint = (
        f"https://bigquery.googleapis.com/bigquery/v2/projects/{s.project}/queries"
    )
    if not cursor:
        body = request_body(s, j, size)
        estimate = await http_json(endpoint, "POST", dict(body, dryRun=True), token)
        if int(estimate["totalBytesProcessed"]) > s.max_bytes:
            raise Failure("budget")
        data = await http_json(endpoint, "POST", body, token)
    else:
        ref = json.loads(cursor)
        if not re.fullmatch("[a-zA-Z0-9_-]+", ref["jobId"]):
            raise Failure("schema")
        data = await http_json(
            endpoint + "/" + ref["jobId"],
            "GET",
            {
                "location": ref["location"],
                "pageToken": ref["pageToken"],
                "maxResults": size,
            },
            token,
        )
    if not data.get("jobComplete") or data.get("errors"):
        raise Failure("server")
    adapter = GooglePatentsExportAdapter()
    rows = []
    for i, row in enumerate(data.get("rows", []), 1):
        content = json.loads(row["f"][0]["v"])
        rec = adapter._parse_row(content, "bigquery.jsonl", i)
        descriptions = content.get("description_localized") or []
        if descriptions:
            rec.description = next(
                (x["text"] for x in descriptions if x.get("language") == "zh"),
                descriptions[0]["text"],
            )
        if (
            not rec.normalized_patent_number
            or j.operation == "detail"
            and rec.normalized_patent_number != j.query
        ):
            raise Failure("schema")
        rows.append(rec)
    ref = data.get("jobReference", {})
    next_page = (
        json.dumps(
            {
                "jobId": ref["jobId"],
                "location": ref.get("location", "US"),
                "pageToken": data["pageToken"],
            }
        )
        if data.get("pageToken")
        else ""
    )
    return rows, next_page
