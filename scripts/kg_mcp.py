"""MCP tools for one explicitly configured kindergarten graph."""
from contextlib import asynccontextmanager
import hashlib
import json
import logging
import os
import re
from typing import Annotated, Literal

import psycopg
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import AsyncConnectionPool
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field, StringConstraints
from starlette.datastructures import Headers
from starlette.responses import Response

from service_guard import Busy, Gate
from reviews import FIELDS, valid_id, validate_additions

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Limit = Annotated[int, Field(ge=1, le=20)]
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def create_server(dsn, pool=None, drafts=False):
    server = FastMCP("Kindergarten KG", stateless_http=True, json_response=True, max_request_body_size=16384)

    async def rows(sql, params):
        try:
            connection = pool.connection() if pool else await psycopg.AsyncConnection.connect(dsn, connect_timeout=3)
            async with connection as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SET TRANSACTION READ ONLY")
                await cur.execute("SET LOCAL statement_timeout = '5s'")
                await cur.execute(sql, params)
                return await cur.fetchall()
        except psycopg.Error:
            raise RuntimeError("知识库暂时不可用") from None

    @server.tool(annotations=READ_ONLY)
    async def search_nodes(query: Text, label: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """按关键词检索名称和教学内容，返回可供 get_node 和 related_nodes 使用的 ID。
        label 可选 Case、Activity、Resource、Philosophy、TheorySupport、GuidingPrinciple。
        """
        result = await rows("""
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
    async def get_node(node_id: Text) -> dict[str, object]:
        """按节点 ID 获取名称、类型和可分享的教学属性。"""
        found = await rows("SELECT id, name, label, subtype, props FROM kg_node WHERE id = %s", (node_id,))
        if not found:
            raise ValueError("未找到节点")
        node = found[0]
        allowed = FIELDS.get(node["label"], [])
        node["props"] = {k: v for k, v in node["props"].items() if k in allowed}
        return node

    @server.tool(annotations=READ_ONLY)
    async def related_nodes(node_id: Text, relation: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """列出直接关联的节点，方向为 src 到 dst。
        relation 可选 HAS_ACTIVITY、USES_RESOURCE、GOVERNED_BY、ALIGNS_WITH、
        SUPPORTED_BY、PART_OF、RELATED_TO。
        """
        result = await rows("""
            SELECT src, src_name, src_label, type, dst, dst_name, dst_label
            FROM kg_triple WHERE (src = %(id)s OR dst = %(id)s)
              AND (%(relation)s::text IS NULL OR type = %(relation)s)
            ORDER BY type, src, dst LIMIT %(limit)s
        """, dict(id=node_id, relation=relation, limit=limit))
        return {"edges": result}

    if drafts:
        register_drafts(server, pool)
    return server


def register_drafts(server, pool):
    @asynccontextmanager
    async def transaction(write=False):
        try:
            async with pool.connection() as conn:
                await conn.execute("SET TRANSACTION READ WRITE" if write else "SET TRANSACTION READ ONLY")
                await conn.execute("SET LOCAL statement_timeout = '5s'")
                yield conn
        except psycopg.Error:
            raise RuntimeError("稿件服务暂不可用，请先查询稿件状态") from None

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    async def save_draft(ctx: Context, draft_id: Annotated[str, Field(pattern=r"^[\w.-]{1,128}$")],
                         nodes: list[dict], edges: list[dict],
                         revision: Annotated[int, Field(ge=0, le=2147483646)] = 0) -> dict[str, object]:
        """提交新增节点和关系供人工审核。只写自己的待审稿，不能改正式知识。
        自选唯一 draft_id。新稿 revision=0，修改传 list_drafts 中的当前版本并完整替换两组数据。
        nodes 例 [{"id":"rain","label":"Case","props":{"name":"观察雨","purpose":"认识自然"}}]。
        edges 例 [{"id":"link","type":"USES_RESOURCE","from":"rain","to":"rs-music"}]。
        仅引用已发布或本稿节点。勿提交个人信息。"""
        author = ctx.request_context.request.state.account
        graph = {"nodes": nodes, "edges": edges}
        encoded = json.dumps(graph, ensure_ascii=False)
        if len(encoded.encode()) > 16384 or "\\u0000" in encoded:
            raise ValueError("稿件过大或包含无效字符")
        ids = [n.get("id") for n in nodes] + [e.get(k) for e in edges for k in ("from", "to")]
        edge_ids = [e.get("id") for e in edges]
        if not all(valid_id(key) for key in ids + edge_ids):
            raise ValueError("每个节点、关系和端点都需要有效 ID")
        async with transaction(write=True) as conn:
            refs = await conn.execute("SELECT id,label FROM public.kg_node WHERE id = ANY(%s)", (ids,))
            triples = await conn.execute("""
                SELECT id,type,src,dst FROM public.kg_triple
                WHERE id = ANY(%s) OR (src = ANY(%s) AND dst = ANY(%s))
            """, (edge_ids, ids, ids))
            validate_additions(graph, dict(await refs.fetchall()), await triples.fetchall())
            if revision:
                cur = await conn.execute("""
                    UPDATE public.kg_mcp_draft SET graph=%s, revision=revision+1, updated_at=now()
                    WHERE author=%s AND draft_id=%s AND revision=%s AND status='pending'
                    RETURNING revision
                """, (Jsonb(graph), author, draft_id, revision))
            else:
                cur = await conn.execute("""
                    INSERT INTO public.kg_mcp_draft (author,draft_id,graph) VALUES (%s,%s,%s)
                    ON CONFLICT DO NOTHING RETURNING revision
                """, (author, draft_id, Jsonb(graph)))
            row = await cur.fetchone()
            if not row:
                raise ValueError("稿件不存在、重复或已更新，请先用 list_drafts 核对")
            return {"draft_id": draft_id, "revision": row[0], "status": "pending"}

    @server.tool(annotations=READ_ONLY)
    async def list_drafts(ctx: Context, status: Literal["pending", "approved", "rejected"] = "pending",
                          after: Annotated[int, Field(ge=0, le=9223372036854775807)] = 0,
                          limit: Limit = 10) -> dict[str, object]:
        """仅查询本人稿件，默认待审核。下一页将上一页最后一条的 id 传入 after。"""
        async with transaction() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("""
                SELECT id,draft_id,revision,status,graph FROM public.kg_mcp_draft
                WHERE author=%s AND status=%s AND id>%s ORDER BY id LIMIT %s
            """, (ctx.request_context.request.state.account, status, after, limit))
            return {"drafts": await cur.fetchall()}


async def token_account(pool, digest):
    async with pool.connection() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        await conn.execute("SET LOCAL statement_timeout = '3s'")
        cursor = await conn.execute("SELECT account FROM public.kg_mcp_token WHERE digest=%s", (digest,))
        row = await cursor.fetchone()
        return row[0] if row else None


class BearerAuth:
    def __init__(self, app, pool, graph):
        self.app = app
        self.pool = pool
        self.graph = graph
        self.gate = Gate(pool.max_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            auth = Headers(scope=scope).getlist("authorization")
            scheme, _, value = auth[0].partition(" ") if len(auth) == 1 else ("", "", "")
            if scheme.lower() == "bearer" and re.fullmatch(r"kg_[A-Za-z0-9_-]{43}", value):
                try:
                    with self.gate.slot():
                        account = await token_account(self.pool, hashlib.sha256(value.encode()).hexdigest())
                        if account and (account == "DEMO") == (self.graph == "demo"):
                            scope.setdefault("state", {})["account"] = account
                            logging.getLogger(__name__).info("MCP authenticated scope=%s account=%s", self.graph, account)
                            return await self.app(scope, receive, send)
                except (Busy, psycopg.Error):
                    response = Response(status_code=503, headers={"Retry-After": "1"})
                    return await response(scope, receive, send)
            response = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            return await response(scope, receive, send)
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
    limit = int(os.getenv("KG_MCP_MAX_INFLIGHT", "8"))
    pool = AsyncConnectionPool(dsn, min_size=0, max_size=limit, open=False, timeout=3,
                               max_waiting=limit, kwargs={"connect_timeout": 3})
    app = create_server(dsn, pool, drafts=os.getenv("KG_MCP_DRAFTS") == graph).streamable_http_app()
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def with_pool(app):
        async with pool, lifespan(app) as state:
            yield state

    app.router.lifespan_context = with_pool
    app.add_middleware(BearerAuth, pool=pool, graph=graph)
    return app
