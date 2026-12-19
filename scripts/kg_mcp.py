"""MCP tools for one explicitly configured kindergarten graph."""
from contextlib import asynccontextmanager
import hashlib
import logging
import os
import re

import psycopg
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from psycopg_pool import AsyncConnectionPool
from starlette.datastructures import Headers
from starlette.responses import Response

from reviews import draft_ontology
from service_guard import Busy, Gate
from knowledge import After, DraftId, DraftStatus, KnowledgeService, Limit, Revision, require_database

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def create_server(dsn, pool=None, drafts=False, *, revisions=False, search_scope=None,
                  encoder_socket=None, graph_scope=None):
    server = FastMCP("Kindergarten KG", stateless_http=True, json_response=True, max_request_body_size=16384)

    source = pool if pool is not None else dsn
    scope = graph_scope or search_scope
    service = KnowledgeService(source, search_scope=scope, encoder_socket=encoder_socket,
                               revisions=drafts and revisions)
    server.add_tool(service.search_nodes, annotations=READ_ONLY)
    server.add_tool(service.get_node, annotations=READ_ONLY)
    server.add_tool(service.related_nodes, annotations=READ_ONLY)

    if search_scope:
        server.add_tool(service.search_knowledge, annotations=READ_ONLY)
        server.add_tool(service.get_teaching_context, annotations=READ_ONLY)
    if drafts:
        register_drafts(server, source, scope, revisions)
    return server


def register_drafts(server, source, scope, revisions):
    @server.tool(annotations=READ_ONLY)
    def get_ontology(label: str | None = None) -> dict[str, object]:
        """投稿前查节点属性、必填项、枚举、关系方向及可修订字段 revision_fields。label 可选，如 Activity。"""
        return draft_ontology(label, revisions)

    def service(ctx):
        return KnowledgeService(source, search_scope=scope, revisions=revisions,
                                draft_author=ctx.request_context.request.state.account)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    async def save_draft(ctx: Context, draft_id: DraftId,
                         nodes: list[dict], edges: list[dict],
                         revision: Revision = 0) -> dict[str, object]:
        """提交新增节点和关系供人工审核。只写自己的待审稿，不能改正式知识。
        请先用 get_ontology 核对字段。活动目标与过程填入 Activity 的 props.content。
        自选唯一 draft_id。新稿 revision=0，修改传 list_drafts 中的当前版本并完整替换两组数据。
        nodes 例 [{"id":"rain","label":"Case","props":{"name":"观察雨","purpose":"认识自然"}}]。
        edges 例 [{"id":"link","type":"USES_RESOURCE","from":"rain","to":"rs-music"}]。
        仅引用已发布或本稿节点。勿提交个人信息。"""
        return await service(ctx).save_draft(draft_id, nodes, edges, revision)

    if revisions:
        @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
        async def propose_revision(ctx: Context, draft_id: DraftId, updates: list[dict],
                                   revision: Revision = 0) -> dict[str, object]:
            """提交已共享节点的部分属性修订，人工审核后生效。先用 get_ontology 查 revision_fields，
            用 get_node 取得每个节点的 base_version。updates 例如
            [{"id":"ac-visit","base_version":"原样复制版本","props":{"content":"观察蝴蝶取食"}}]。
            使用新 draft_id，revision=0。修改自己的待审修订稿时传当前稿件 revision 和完整 updates。
            不改名称、类型、关系或私有字段。禁止个人信息。"""
            return await service(ctx).propose_revision(draft_id, updates, revision)

    @server.tool(annotations=READ_ONLY)
    async def list_drafts(ctx: Context, status: DraftStatus = "pending",
                          after: After = 0,
                          limit: Limit = 10) -> dict[str, object]:
        """仅查询本人稿件，默认待审核。下一页将上一页最后一条的 id 传入 after。"""
        return await service(ctx).list_drafts(status, after, limit)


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
    require_database(dsn, "KG_MCP_DSN")
    if "KG_MCP_TOKEN" in os.environ:
        raise ValueError("Remove the shared KG_MCP_TOKEN from the server")
    graph = os.getenv("KG_MCP_SCOPE")
    if graph not in ("live", "demo"):
        raise ValueError("Set KG_MCP_SCOPE to live or demo")
    search_scope = os.getenv("KG_AI_SEARCH")
    if search_scope and search_scope != graph:
        raise ValueError("KG_AI_SEARCH must match KG_MCP_SCOPE")
    limit = int(os.getenv("KG_MCP_MAX_INFLIGHT", "8"))
    pool = AsyncConnectionPool(dsn, min_size=0, max_size=limit, open=False, timeout=3,
                               max_waiting=limit, kwargs={"connect_timeout": 3})
    server = create_server(dsn, pool, drafts=os.getenv("KG_MCP_DRAFTS") == graph,
                           revisions=os.getenv("KG_MCP_REVISIONS") == graph,
                           graph_scope=graph, search_scope=search_scope, encoder_socket=os.getenv("KG_ENCODER_SOCKET"))
    app = server.streamable_http_app()
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def with_pool(app):
        async with pool, lifespan(app) as state:
            yield state

    app.router.lifespan_context = with_pool
    app.add_middleware(BearerAuth, pool=pool, graph=graph)
    return app
