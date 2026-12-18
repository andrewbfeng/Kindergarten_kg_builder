"""Read-only MCP tools for one explicitly configured kindergarten graph."""
import hashlib
import logging
import os
import re
from typing import Annotated

import psycopg
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints
from starlette.datastructures import Headers
from starlette.responses import Response

# Search only the fields exposed by the integration. kg_node.content also
# includes staff names and private notes. New fields require explicit review.
FIELDS = {
    "Case": ["case_format", "origin", "purpose", "age_group", "domain", "theme_network",
             "summary_reflection", "maturity"],
    "Activity": ["category", "organization", "question", "content"],
    "Resource": ["is_community", "description", "quantity", "specs", "age_suitability",
                 "safety_notes", "availability", "condition", "tags"],
    "Philosophy": ["statement", "explanation", "do", "dont", "origin"],
    "TheorySupport": ["author", "key_points", "citation", "year", "credibility", "tags"],
    "GuidingPrinciple": ["issuer", "level", "doc_number", "requirement", "strength",
                         "check_method", "effective_date", "tags"],
}
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Limit = Annotated[int, Field(ge=1, le=20)]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def create_server(dsn):
    server = FastMCP("Kindergarten KG", stateless_http=True, json_response=True, max_request_body_size=16384)

    def rows(sql, params):
        try:
            with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=3) as conn:
                conn.read_only = True
                conn.execute("SET LOCAL statement_timeout = '5s'")
                return conn.execute(sql, params).fetchall()
        except psycopg.Error:
            raise RuntimeError("知识库暂时不可用") from None

    @server.tool(annotations=READ_ONLY)
    def search_nodes(query: Text, label: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """按关键词检索名称和教学内容，返回可供 get_node 和 related_nodes 使用的 ID。
        label 可选 Case、Activity、Resource、Philosophy、TheorySupport、GuidingPrinciple。
        """
        result = rows("""
            SELECT id, name, label, subtype FROM kg_node
            WHERE (%(label)s::text IS NULL OR label = %(label)s)
              AND (strpos(lower(name), lower(%(q)s)) > 0 OR EXISTS (
                  SELECT FROM jsonb_each_text(props) p
                  WHERE (%(fields)s -> label) ? p.key AND strpos(lower(p.value), lower(%(q)s)) > 0
              ))
            ORDER BY (strpos(lower(name), lower(%(q)s)) > 0) DESC, id
            LIMIT %(limit)s
        """, dict(q=query, label=label, limit=limit, fields=Jsonb(FIELDS)))
        return {"nodes": result}

    @server.tool(annotations=READ_ONLY)
    def get_node(node_id: Text) -> dict[str, object]:
        """按节点 ID 获取名称、类型和可分享的教学属性。"""
        found = rows("SELECT id, name, label, subtype, props FROM kg_node WHERE id = %s", (node_id,))
        if not found:
            raise ValueError("未找到节点")
        node = found[0]
        allowed = FIELDS.get(node["label"], [])
        node["props"] = {k: v for k, v in node["props"].items() if k in allowed}
        return node

    @server.tool(annotations=READ_ONLY)
    def related_nodes(node_id: Text, relation: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """列出直接关联的节点，方向为 src 到 dst。
        relation 可选 HAS_ACTIVITY、USES_RESOURCE、GOVERNED_BY、ALIGNS_WITH、
        SUPPORTED_BY、PART_OF、RELATED_TO。
        """
        result = rows("""
            SELECT src, src_name, src_label, type, dst, dst_name, dst_label
            FROM kg_triple WHERE (src = %(id)s OR dst = %(id)s)
              AND (%(relation)s::text IS NULL OR type = %(relation)s)
            ORDER BY type, src, dst LIMIT %(limit)s
        """, dict(id=node_id, relation=relation, limit=limit))
        return {"edges": result}

    return server


async def token_account(dsn, digest):
    async with await psycopg.AsyncConnection.connect(dsn, connect_timeout=3) as conn:
        await conn.set_read_only(True)
        await conn.execute("SET LOCAL statement_timeout = '3s'")
        cursor = await conn.execute("SELECT account FROM public.kg_mcp_token WHERE digest=%s", (digest,))
        row = await cursor.fetchone()
        return row[0] if row else None


class BearerAuth:
    def __init__(self, app, dsn, graph):
        self.app = app
        self.dsn = dsn
        self.graph = graph

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            auth = Headers(scope=scope).getlist("authorization")
            scheme, _, value = auth[0].partition(" ") if len(auth) == 1 else ("", "", "")
            account = None
            if scheme.lower() == "bearer" and re.fullmatch(r"kg_[A-Za-z0-9_-]{43}", value):
                try:
                    account = await token_account(self.dsn, hashlib.sha256(value.encode()).hexdigest())
                except psycopg.Error:
                    return await Response(status_code=503)(scope, receive, send)
            if not account or (account == "DEMO") != (self.graph == "demo"):
                response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
                return await response(scope, receive, send)
            logging.getLogger(__name__).info("MCP authenticated scope=%s account=%s", self.graph, account)
        await self.app(scope, receive, send)


def create_app():
    """Uvicorn factory. Never inherit the teacher website's database selection."""
    dsn = os.getenv("KG_MCP_DSN", "")
    try:
        database = conninfo_to_dict(dsn).get("dbname")
    except psycopg.Error:
        database = None
    if not database:
        raise ValueError("KG_MCP_DSN must specify a database")
    if "KG_MCP_TOKEN" in os.environ:
        raise ValueError("Remove the shared KG_MCP_TOKEN from the server")
    graph = os.getenv("KG_MCP_SCOPE")
    if graph not in ("live", "demo"):
        raise ValueError("Set KG_MCP_SCOPE to live or demo")
    app = create_server(dsn).streamable_http_app()
    app.add_middleware(BearerAuth, dsn=dsn, graph=graph)
    return app
