"""Bounded per-session evidence snapshots, optionally retained by local stdio."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import sqlite3
import uuid

from mcp.types import EmbeddedResource, TextContent, TextResourceContents, Tool

EXPORT = Tool(
    name="export_analysis_report",
    description=(
        "按顺序汇总本会话中已返回的 record_id，返回摘要和内嵌静态 HTML，不重新执行分析或写入客户端路径。"
        "仅本地 stdio 显式开启历史后可读取同一数据目录的旧记录。缺失、已清理或无权读取时失败。"
        '示例: {"record_ids":["0123456789abcdef0123456789abcdef"]}（替换为真实编号）。'
        "算法: snapshot-report v1。禁止结论: 把截断结果视为完整数据，或混合不同版本推断趋势。"
    ),
    inputSchema={
        "type": "object", "additionalProperties": False, "required": ["record_ids"],
        "properties": {
            "record_ids": {
                "description": "从分析结果末尾取得的记录编号，按报告顺序排列，不可重复",
                "type": "array", "minItems": 1, "maxItems": 10, "uniqueItems": True,
                "items": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
            },
            "title": {"type": "string", "description": "报告纯文本标题", "default": "专利分析报告", "maxLength": 120},
        },
    },
)

RETAIN = 100
MAX_CHARS = 64_000


def _is_private_directory(root):
    info = root.lstat()
    if root.is_symlink() or getattr(info, "st_file_attributes", 0) & 0x400:  # reparse point
        return False
    if os.name != "nt":
        return not info.st_mode & 0o077 and info.st_uid == os.getuid()

    # Windows stat() exposes read-only flags, not access permissions. Verify
    # the ACL created by mkdir(0700), including the OWNER RIGHTS entry.
    import win32api
    import win32con
    import win32security as security

    with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
        user = security.GetTokenInformation(token, security.TokenUser)[0]
    descriptor = security.GetNamedSecurityInfo(
        str(root), security.SE_FILE_OBJECT,
        security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION,
    )
    acl = descriptor.GetSecurityDescriptorDacl()
    if descriptor.GetSecurityDescriptorOwner() != user or acl is None:
        return False
    allowed = (
        user, security.CreateWellKnownSid(security.WinLocalSystemSid, None),
        security.CreateWellKnownSid(security.WinBuiltinAdministratorsSid, None),
        security.ConvertStringSidToSid("S-1-3-4"),
    )
    for i in range(acl.GetAceCount()):
        ace = acl.GetAce(i)
        if ace[0][0] == security.ACCESS_DENIED_ACE_TYPE:
            continue
        if ace[0][0] != security.ACCESS_ALLOWED_ACE_TYPE or ace[2] not in allowed:
            return False
    return True


def open_history(input_dir, directory=""):
    if not directory:
        db = sqlite3.connect(":memory:")
    else:
        root = Path(directory).expanduser()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _is_private_directory(root):
            raise PermissionError("MCP_HISTORY_DIR must be a private directory (0700)")
        source = sha256(str(Path(input_dir).resolve()).encode()).hexdigest()
        path = root / (source + ".sqlite3")
        if path.is_symlink():
            raise PermissionError("History file must not be a symbolic link")
        fd = os.open(path, os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
        os.close(fd)
        db = sqlite3.connect(path)
    db.execute("PRAGMA secure_delete=ON")
    db.execute("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY, created TEXT, tool TEXT, body TEXT)")
    return db


def save_record(db, name, params, text, limits, summary, *, version_id, content_hash):
    record_id = uuid.uuid4().hex
    created = datetime.now(timezone.utc).isoformat()
    truncated = '"_truncated": true' in text or len(text) > MAX_CHARS
    body = json.dumps({
        "record_id": record_id, "created": created, "tool": name, "parameters": params,
        "version_id": version_id, "content_hash": content_hash,
        "summary": summary[:2000], "limitations": limits, "truncated": truncated,
        "result": json.loads(text) if len(text) <= MAX_CHARS else text[:MAX_CHARS],
    }, ensure_ascii=False, default=str)
    with db:
        db.execute("INSERT INTO records VALUES(?,?,?,?)", (record_id, created, name, body))
        db.execute("DELETE FROM records WHERE rowid NOT IN (SELECT rowid FROM records ORDER BY rowid DESC LIMIT ?)", (RETAIN,))
    return TextContent(type="text", text=json.dumps({"record_id": record_id, "snapshot_truncated": truncated}))


def export_report(db, record_ids, title="专利分析报告"):
    heading = escape(title)
    sections = [
        '<!doctype html><html lang="zh"><meta charset="utf-8">',
        """<meta http-equiv="Content-Security-Policy" content="default-src 'none'">""",
        f"<title>{heading}</title><h1>{heading}</h1>",
        "<p>各节按原始数据版本单独展示。truncated 为 true 时仅保留部分结果。</p>",
    ]
    for number, record_id in enumerate(record_ids, 1):
        row = db.execute("SELECT tool, body FROM records WHERE id=?", (record_id,)).fetchone()
        if not row:
            raise ValueError("记录不可用，请检查会话和 record_ids 或重新分析")
        tool, body = row
        record = json.loads(body)
        sections.append(f"<h2>{number}. {escape(tool)}</h2><p>版本 {escape(record['version_id'])}</p>")
        parameters = json.dumps(record["parameters"], ensure_ascii=False)
        restrictions = "、".join(record["limitations"]) or "仅供数据集范围内复核"
        sections.extend([
            f"<p>{escape(record['summary'])}</p>",
            f"<p>执行时间 {escape(record['created'])} · 记录 {escape(record_id)}</p>",
            f"<p>参数 <code>{escape(parameters)}</code></p>",
            f"<p>结论限制 {escape(restrictions)}</p>",
        ])
        if record["truncated"]:
            sections.append("<p>证据已截断，请缩小分析范围。</p>")
        content = json.dumps(record, ensure_ascii=False, indent=2)
        sections.append(f"<details><summary>查看证据与数据指纹</summary><pre>{escape(content)}</pre></details>")
    sections.append("</html>")
    return [
        TextContent(type="text", text=f"{title}（{len(record_ids)} 项分析，按版本列示）"),
        EmbeddedResource(type="resource", resource=TextResourceContents(
            uri=f"report://analysis/{uuid.uuid4().hex}", mimeType="text/html", text="\n".join(sections),
        )),
    ]


def main():
    import argparse
    from patent_mcp.config import MCPServerConfig

    parser = argparse.ArgumentParser(description="Manage local MCP history for MCP_INPUT_DIR")
    parser.add_argument("action", choices=["list", "clear"])
    args = parser.parse_args()
    config = MCPServerConfig.from_env()
    if not config.history_dir:
        parser.error("MCP_HISTORY_DIR not configured")
    with closing(open_history(config.input_dir, config.history_dir)) as db:
        if args.action == "clear":
            with db:
                db.execute("DELETE FROM records")
        else:
            for row in db.execute("SELECT id, created, tool FROM records ORDER BY rowid DESC"):
                print(*row)


if __name__ == "__main__":
    main()
