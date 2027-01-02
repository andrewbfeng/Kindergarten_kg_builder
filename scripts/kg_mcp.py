"""MCP tools for one explicitly configured kindergarten graph."""
from contextlib import asynccontextmanager
import hashlib
import logging
import os
import re
import time

import psycopg
from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from psycopg_pool import AsyncConnectionPool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from reviews import draft_ontology
from service_guard import Busy, Gate
from knowledge import After, DraftId, DraftStatus, KnowledgeService, Limit, Revision, require_database

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


# Cumulative grants. The service still controls which tools are enabled.
READ = {"search_nodes", "get_node", "related_nodes", "search_knowledge", "check_connection",
        "get_teaching_context", "get_ontology"}
GRANTS = {"read": READ, "drafts": READ | {"list_drafts", "list_versions"},
          "write": READ | {"list_drafts", "list_versions", "request_undo", "validate_draft", "save_draft", "propose_revision"}}


def audit(state, operation, result):
    logging.getLogger(__name__).info(
        "time=%d account=%s client=%s operation=%s result=%s", time.time(),
        state.get("account", "local"), state.get("client", "legacy"), operation, result)


class SchoolMCP(FastMCP):
    def identity(self):
        request = self.get_context().request_context.request
        return request.scope.get("state", {}) if request is not None else {}

    async def permitted_tools(self):
        state = self.identity()
        permitted = GRANTS[state.get("access", "write")]
        return [tool for tool in await super().list_tools() if tool.name in permitted]

    async def list_tools(self):
        tools = await self.permitted_tools()
        audit(self.identity(), "tools/list", "ok")
        return tools

    async def call_tool(self, name, arguments):
        state = self.identity()
        if name not in GRANTS[state.get("access", "write")]:
            audit(state, name if name in GRANTS["write"] else "unknown", "denied")
            raise PermissionError("没有此工具的权限")
        try:
            result = await super().call_tool(name, arguments)
        except Exception:
            audit(state, name, "error")
            raise
        invalid = name == "validate_draft" and isinstance(result, tuple) and result[1].get("valid") is False
        audit(state, name, "invalid" if invalid else "ok")
        return result


def create_server(dsn, pool=None, drafts=False, *, revisions=False, search_scope=None,
                  encoder_socket=None, graph_scope=None, service=None):
    server = SchoolMCP("Kindergarten KG", stateless_http=True, json_response=True, max_request_body_size=16384)

    source = pool if pool is not None else dsn
    scope = graph_scope or search_scope
    service = service or KnowledgeService(source, search_scope=scope, encoder_socket=encoder_socket,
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
    async def check_connection() -> dict[str, object]:
        """只读核对本次连接的环境、服务器时间和授权工具。不会返回账号、令牌或教学内容。"""
        tools = sorted(tool.name for tool in await server.permitted_tools())
        return {"scope": scope, "server_time": int(time.time()), "tools": tools,
                "summary_only": "list_drafts" in tools}

    @server.tool(annotations=READ_ONLY)
    def get_ontology(label: str | None = None) -> dict[str, object]:
        """投稿前查节点属性、必填项、枚举、关系方向及可修订字段 revision_fields。label 可选，如 Activity。"""
        return draft_ontology(label, revisions)

    def service(ctx):
        return KnowledgeService(source, search_scope=scope, revisions=revisions,
                                draft_author=ctx.request_context.request.state.account)

    @server.tool(annotations=READ_ONLY)
    async def validate_draft(ctx: Context, draft_id: DraftId, nodes: list[dict], edges: list[dict],
                             revision: Revision = 0) -> dict[str, object]:
        """只读预检新增稿，参数同 save_draft。检查 valid 和 issues，关系 index 从 1 开始。
        不会保存。预检通过后请老师确认，再单独投稿。"""
        return await service(ctx).validate_draft(draft_id, nodes, edges, revision)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    async def save_draft(ctx: Context, draft_id: DraftId,
                         nodes: list[dict], edges: list[dict],
                         revision: Revision = 0) -> dict[str, object]:
        """提交新增节点和关系供人工审核。只写自己的待审稿，不能改正式知识。
        请先用 get_ontology 核对字段，再用 validate_draft 预检。活动目标与过程填入 Activity 的 props.content。
        自选唯一 draft_id。新稿 revision=0，修改传 list_drafts 中的当前版本并完整替换两组数据。
        nodes 例 [{"id":"rain","label":"Case","props":{"name":"观察雨","purpose":"认识自然"}}]。
        edges 例 [{"id":"link","type":"USES_RESOURCE","from":"rain","to":"rs-music"}]。
        仅补关系用 nodes=[]。端点可用本稿新节点、AI 可查节点或同账号已通过新增稿中的节点 ID。
        用 list_drafts(status="approved") 核对 graph.nodes。已撤销或删除的节点须重新核实，勿重复建节点或提交个人信息。"""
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
                          limit: Limit = 10, summary_only: bool = False) -> dict[str, object]:
        """仅查询本人稿件，默认待审核。下一页将上一页最后一条的 id 传入 after。
        approved 表示已通过并发布到园内。历史稿不代表当前内容或 AI 共享状态。
        续建优先传 summary_only=true，按 pending、approved、rejected 分页，next_after 为空时结束。
        摘要仅列节点、关系结构及修订目标。同账号仅可引用当前仍有效的新增节点。曾经通过的节点可能已撤销或删除，补关系先用 validate_draft。"""
        return await service(ctx).list_drafts(status, after, limit, summary_only)

    if scope and os.getenv("KG_GRAPH_HISTORY") == scope:
        @server.tool(annotations=READ_ONLY)
        async def list_versions(ctx: Context, before: After = 0, limit: Limit = 10) -> dict[str, object]:
            """仅查询本人已发布变更摘要，按版本倒序。下一页传 next_before。不含教学正文。"""
            return await service(ctx).list_versions(before, limit)

        @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
        async def request_undo(ctx: Context, version: After) -> dict[str, object]:
            """经本人确认后，提交本人版本的撤销申请。仍需人工处理，不会直接修改图谱。"""
            return await service(ctx).request_undo(version)


async def token_account(pool, digest):
    async with pool.connection() as conn:
        await conn.execute("SET TRANSACTION READ ONLY")
        await conn.execute("SET LOCAL statement_timeout = '3s'")
        cursor = await conn.execute("SELECT account FROM public.kg_mcp_token WHERE digest=%s", (digest,))
        row = await cursor.fetchone()
        return row[0] if row else None


async def authenticate(pool, graph, clients, headers):
    auth = headers.getlist("authorization")
    scheme, _, token = auth[0].partition(" ") if len(auth) == 1 else ("", "", "")
    if scheme.lower() != "bearer" or not re.fullmatch(r"kg_[A-Za-z0-9_-]{43}", token):
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    account = await token_account(pool, digest)
    client, access = "legacy", "write"
    if account is None and clients:
        async with pool.connection() as conn:
            await conn.execute("SET TRANSACTION READ ONLY")
            await conn.execute("SET LOCAL statement_timeout = '3s'")
            cursor = await conn.execute("""SELECT account,id,access FROM public.kg_agent_client
                                           WHERE digest=%s AND expires_at > clock_timestamp()""", (digest,))
            row = await cursor.fetchone()
            if row:
                account, client, access = row
    if account and (account == "DEMO") == (graph == "demo"):
        return dict(account=account, client=str(client), access=access)


class BearerAuth:
    def __init__(self, app, pool, graph, clients):
        self.app = app
        self.pool = pool
        self.graph = graph
        self.clients = clients
        self.gate = Gate(pool.max_size)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        try:
            with self.gate.slot():
                state = await authenticate(self.pool, self.graph, self.clients, Headers(scope=scope))
                if state:
                    scope.setdefault("state", {}).update(state)
                    audit(state, "authenticate", "ok")
                    # This stateless server never sends unsolicited notifications.
                    # An idle SDK GET stream would otherwise hold a gate slot indefinitely.
                    if scope["method"] == "GET" and scope["path"] == "/mcp":
                        response = JSONResponse({"error": "method_not_allowed"}, status_code=405,
                                                headers={"Allow": "POST", "Cache-Control": "no-store"})
                        return await response(scope, receive, send)
                    return await self.app(scope, receive, send)
        except (Busy, psycopg.Error) as error:
            reason = "database"
            if isinstance(error, Busy):
                reason = "cooldown" if error.args == ("cooldown",) else "capacity"
            audit({"account": "-", "client": "-"}, "reject", reason)
            response = JSONResponse({"error": "unavailable"}, status_code=503,
                                    headers={"Retry-After": "1", "Cache-Control": "no-store"})
            return await response(scope, receive, send)
        audit({"account": "-", "client": "-"}, "authenticate", "denied")
        response = JSONResponse({"error": "unauthorized"}, status_code=401,
                                headers={"WWW-Authenticate": "Bearer", "Cache-Control": "no-store"})
        return await response(scope, receive, send)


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
    drafts = os.getenv("KG_MCP_DRAFTS") == graph
    revisions = os.getenv("KG_MCP_REVISIONS") == graph
    socket = os.getenv("KG_ENCODER_SOCKET")
    service = KnowledgeService(pool, search_scope=graph, encoder_socket=socket, revisions=drafts and revisions)
    server = create_server(dsn, pool, drafts=drafts, revisions=revisions, graph_scope=graph,
                           search_scope=search_scope, encoder_socket=socket, service=service)
    app = server.streamable_http_app()
    if os.getenv("KG_AGENT_API") == search_scope == graph:
        from agent_api import register
        register(app, service, audit)
    lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def with_pool(app):
        async with pool, lifespan(app) as state:
            yield state

    app.router.lifespan_context = with_pool
    app.add_middleware(BearerAuth, pool=pool, graph=graph, clients=os.getenv("KG_AGENT_CLIENTS") == graph)
    return app
