"""Agent-facing knowledge operations on a single server-selected graph."""
from contextlib import asynccontextmanager
import json
from typing import Annotated, Literal

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import Field, StringConstraints, validate_call

from reviews import FIELDS, valid_id, validate_additions

DRAFT_ERROR = "稿件服务暂不可用，请先查询稿件状态"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Limit = Annotated[int, Field(ge=1, le=20)]
DraftId = Annotated[str, Field(pattern=r"^[\w.-]{1,128}$")]
Revision = Annotated[int, Field(ge=0, le=2147483646)]
DraftStatus = Literal["pending", "approved", "rejected"]
After = Annotated[int, Field(ge=0, le=9223372036854775807)]


def require_database(dsn, name="Graph DSN"):
    try:
        database = conninfo_to_dict(dsn).get("dbname")
    except psycopg.Error:
        database = None
    if not database:
        raise ValueError(f"{name} must specify a database")


class KnowledgeService:
    """Bind the graph and optional authenticated draft owner outside tool arguments."""

    def __init__(self, source: str | AsyncConnectionPool, *, draft_author=None):
        require_database(source if isinstance(source, str) else source.conninfo)
        self._source = source
        self._draft_author = draft_author

    @asynccontextmanager
    async def _transaction(self, *, write=False, error="知识库暂时不可用"):
        try:
            if isinstance(self._source, str):
                connection = await psycopg.AsyncConnection.connect(self._source, connect_timeout=3)
            else:
                connection = self._source.connection()
            async with connection as conn:
                await conn.execute("SET TRANSACTION READ WRITE" if write else "SET TRANSACTION READ ONLY")
                await conn.execute("SET LOCAL statement_timeout = '5s'")
                yield conn
        except psycopg.Error:
            raise RuntimeError(error) from None

    async def _rows(self, sql, params):
        async with self._transaction() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    @validate_call
    async def search_nodes(self, query: Text, label: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """按关键词检索名称和教学内容，返回可供 get_node 和 related_nodes 使用的 ID。
        label 可选 Case、Activity、Resource、Philosophy、TheorySupport、GuidingPrinciple。
        """
        result = await self._rows("""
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

    @validate_call
    async def get_node(self, node_id: Text) -> dict[str, object]:
        """按节点 ID 获取名称、类型和可分享的教学属性。"""
        found = await self._rows("SELECT id, name, label, subtype, props FROM kg_node WHERE id = %s", (node_id,))
        if not found:
            raise ValueError("未找到节点")
        node = found[0]
        allowed = FIELDS.get(node["label"], [])
        node["props"] = {k: v for k, v in node["props"].items() if k in allowed}
        return node

    @validate_call
    async def related_nodes(self, node_id: Text, relation: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """列出直接关联的节点，方向为 src 到 dst。
        relation 可选 HAS_ACTIVITY、USES_RESOURCE、GOVERNED_BY、ALIGNS_WITH、
        SUPPORTED_BY、PART_OF、RELATED_TO。
        """
        result = await self._rows("""
            SELECT src, src_name, src_label, type, dst, dst_name, dst_label
            FROM kg_triple WHERE (src = %(id)s OR dst = %(id)s)
              AND (%(relation)s::text IS NULL OR type = %(relation)s)
            ORDER BY type, src, dst LIMIT %(limit)s
        """, dict(id=node_id, relation=relation, limit=limit))
        return {"edges": result}

    def _author(self):
        if not self._draft_author:
            raise PermissionError("未授权访问稿件")
        return self._draft_author

    @validate_call
    async def save_draft(self, draft_id: DraftId,
                         nodes: list[dict], edges: list[dict],
                         revision: Revision = 0) -> dict[str, object]:
        author = self._author()
        graph = {"nodes": nodes, "edges": edges}
        encoded = json.dumps(graph, ensure_ascii=False)
        if len(encoded.encode()) > 16384 or "\\u0000" in encoded:
            raise ValueError("稿件过大或包含无效字符")
        ids = [n.get("id") for n in nodes] + [e.get(k) for e in edges for k in ("from", "to")]
        edge_ids = [e.get("id") for e in edges]
        if not all(valid_id(key) for key in ids + edge_ids):
            raise ValueError("每个节点、关系和端点都需要有效 ID")
        async with self._transaction(write=True, error=DRAFT_ERROR) as conn:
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

    @validate_call
    async def list_drafts(self, status: DraftStatus = "pending",
                          after: After = 0,
                          limit: Limit = 10) -> dict[str, object]:
        author = self._author()
        async with self._transaction(error=DRAFT_ERROR) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("""
                SELECT id,draft_id,revision,status,graph FROM public.kg_mcp_draft
                WHERE author=%s AND status=%s AND id>%s ORDER BY id LIMIT %s
            """, (author, status, after, limit))
            return {"drafts": await cur.fetchall()}
