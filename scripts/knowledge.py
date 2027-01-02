"""Agent-facing knowledge operations on a single server-selected graph."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
from typing import Annotated, Literal
from urllib.parse import quote

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import Field, StringConstraints, validate_call

import kg
from reviews import (EDITABLE_SQL, DuplicateCase, addition_issues, ensure_distinct_cases,
                     revision_diff, revision_ids, valid_id, validate_additions)

DRAFT_ERROR = "稿件服务暂不可用，请先查询稿件状态"
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Limit = Annotated[int, Field(ge=1, le=20)]
DraftId = Annotated[str, Field(pattern=r"^[\w.-]{1,128}$")]
Revision = Annotated[int, Field(ge=0, le=2147483646)]
DraftStatus = Literal["pending", "approved", "rejected"]
After = Annotated[int, Field(ge=0, le=9223372036854775807)]


GROUPS = {"Case": "cases", "Activity": "activities", "Resource": "resources",
          "GuidingPrinciple": "guidelines", "TheorySupport": "theories", "Philosophy": "philosophies"}


class DraftTooLarge(ValueError):
    pass


def check_draft_size(graph):
    encoded = json.dumps(graph, ensure_ascii=False)
    if "\\u0000" in encoded:
        raise ValueError("稿件包含无效字符")
    if len(encoded.encode()) > 16384:
        raise DraftTooLarge("稿件过大，请缩小本批，单项超限请老师确认如何调整")


def age_options(age_group):
    if age_group is None:
        return None
    fields = kg.ONTOLOGY["labels"]["Case"]["properties"]
    for option in next(field["options"] for field in fields if field["key"] == "age_group"):
        short = option.split()[0]
        if age_group in (short, option):
            return [short, option]
    raise ValueError("不支持的年龄段")


def add_citation(result, seen, node, scope, relation=None):
    """Admit a complete node and its incoming link together or skip both."""
    new = node["id"] not in seen
    if (new and len(seen) >= 24) or (relation and len(result["relations"]) >= 48):
        result["truncated"] = True
        return False
    group = result[GROUPS[node["label"]]]
    if new:
        public = {k: node[k] for k in ("id", "name", "label", "fields")}
        content = json.dumps(public, sort_keys=True, ensure_ascii=False).encode()
        group.append({**node, "version": hashlib.sha256(content).hexdigest(),
                      "source": f"/#kg={scope}&node={quote(node['id'], safe='')}"})
    if relation:
        result["relations"].append(relation)
    if len(json.dumps(result, ensure_ascii=False).encode()) > 32768:
        if new:
            group.pop()
        if relation:
            result["relations"].pop()
        result["truncated"] = True
        return False
    seen.add(node["id"])
    return new


async def query_vector(path, query):
    """One normalized vector via the existing isolated encoder's line protocol."""
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(json.dumps([kg.query_text(query)]).encode() + b"\n")
        await writer.drain()
        rows = json.loads(await reader.readuntil(b"\n"))
    finally:
        writer.close()
        await writer.wait_closed()
    if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], list)
            or len(rows[0]) != kg.EMBED_DIM or any(type(x) not in (int, float) or not -1 <= x <= 1 for x in rows[0])
            or not 0.95 <= sum(x*x for x in rows[0]) <= 1.05):
        raise ValueError("Invalid encoder response")
    return json.dumps(rows[0])


def require_database(dsn, name="Graph DSN"):
    try:
        database = conninfo_to_dict(dsn).get("dbname")
    except psycopg.Error:
        database = None
    if not database:
        raise ValueError(f"{name} must specify a database")


class KnowledgeService:
    """Bind the graph and optional authenticated draft owner outside tool arguments."""

    def __init__(self, source: str | AsyncConnectionPool, *, draft_author=None,
                 search_scope=None, encoder_socket=None, revisions=False):
        require_database(source if isinstance(source, str) else source.conninfo)
        self._source = source
        self._draft_author = draft_author
        self._revisions = revisions
        self._search_scope = search_scope
        self._encoder_socket = encoder_socket
        self._encoding = asyncio.Lock()

    @asynccontextmanager
    async def _transaction(self, *, write=False, error="知识库暂时不可用"):
        try:
            if isinstance(self._source, str):
                connection = await psycopg.AsyncConnection.connect(self._source, connect_timeout=3)
            else:
                connection = self._source.connection()
            async with connection as conn:
                await conn.execute("SET TRANSACTION READ WRITE" if write else
                                   "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                await conn.execute("SET LOCAL statement_timeout = '5s'")
                # Reject unbound, mismatched and pre-approval databases even without vectors.
                cursor = await conn.execute("SELECT scope FROM public.kg_ai_binding")
                row = await cursor.fetchone()
                if not row or (self._search_scope is not None and row[0] != self._search_scope):
                    raise PermissionError("知识检索范围不匹配")
                yield conn
        except psycopg.Error:
            raise RuntimeError(error) from None

    async def _rows(self, sql, params):
        async with self._transaction() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    @validate_call
    async def search_nodes(self, query: Text | None = None, label: Text | None = None, limit: Limit = 10,
                           domain: Literal["健康", "语言", "社会", "科学", "艺术"] | None = None) -> dict[str, list[dict]]:
        """按完整 ID 或关键词检索已共享的名称和教学内容。补录先用 label=Case 和核心名称核对主节点。
        domain 按发展领域精确筛选儿童发展目标，可单独使用。已知 ID 用 get_node。未命中或多项匹配请老师核对，勿自动新建案例。
        label 可选 Case、Activity、Resource、Philosophy、TheorySupport、GuidingPrinciple。
        """
        if not query and not domain:
            raise ValueError("请填写关键词或发展领域")
        result = await self._rows("""
            SELECT id, name, label, subtype FROM public.kg_ai_current
            WHERE (%(label)s::text IS NULL OR label = %(label)s)
              AND (%(domain)s::text IS NULL OR (label='Philosophy' AND subtype='DevelopmentGoal'
                   AND (fields->'domain') ? %(domain)s))
              AND (%(q)s::text IS NULL OR id=%(q)s OR strpos(lower(name), lower(%(q)s)) > 0 OR EXISTS (
                  SELECT FROM jsonb_each_text(fields) p
                  WHERE strpos(lower(p.value), lower(%(q)s)) > 0
              ))
            ORDER BY (id=%(q)s) DESC, (strpos(lower(name), lower(%(q)s)) > 0) DESC, id
            LIMIT %(limit)s
        """, dict(q=query, label=label, limit=limit, domain=domain))
        return {"nodes": result}

    @validate_call
    async def search_knowledge(self, query: Text, label: Text | None = None,
                               limit: Limit = 10) -> dict[str, object]:
        """在可分享的已发布知识中组合关键词和语义检索。返回节点 ID、名称、类型及命中方式。
        label 可选 Case、Activity、Resource、Philosophy、TheorySupport、GuidingPrinciple。
        mode=keyword 表示仅关键词可用。没有依据时请明确说明，勿提交个人信息。"""
        async with self._matches(query, label, limit) as (_, result):
            return result

    @validate_call
    async def get_teaching_context(self, topic: Text, age_group: Text | None = None,
                                   prefer_community_resources: bool = False,
                                   limit: Annotated[int, Field(ge=1, le=5)] = 3) -> dict[str, object]:
        """按主题查案例与关联的活动、资源、安全注意、指导原则、理论和理念。limit 限制案例数。
        age_group 可选托班、小班、中班、大班、混龄。优先社区资源时设置 prefer_community_resources。
        引用请保留节点 ID、版本和来源，区分资料与建议。空列表表示本次没有返回依据。"""
        ages = age_options(age_group)
        async with self._matches(topic, "Case", limit + 1, ages, context=True) as (cur, result):
            cases = result.pop("nodes")
            result.update({name: [] for name in GROUPS.values()})
            result.update(relations=[], truncated=len(cases) > limit)
            seen = set()
            for case in cases[:limit]:
                add_citation(result, seen, case, self._search_scope)
            frontier = [node["id"] for node in result["cases"]]
            for _ in range(2):
                if not frontier:
                    break
                # Only IDs already admitted by the filtered view can become sources.
                await cur.execute("""
                    SELECT src, type, dst AS id, dst_label AS label, dst_name AS name, dst_fields AS fields
                    FROM public.kg_ai_link
                    WHERE src=ANY(%(ids)s) AND scope=%(scope)s AND dst_label <> 'Case'
                      AND type IN ('HAS_ACTIVITY','USES_RESOURCE','GOVERNED_BY',
                                   'SUPPORTED_BY','ALIGNS_WITH','PART_OF',
                                   'RESPONDS_TO','SUPPORTS_GOAL','FULFILLS_VISION')
                      AND (%(ages)s::text[] IS NULL OR dst_label <> 'Resource'
                           OR NOT dst_fields ? 'age_suitability' OR dst_fields->'age_suitability' = '[]'::jsonb
                           OR dst_fields->'age_suitability' ?| %(ages)s::text[])
                    ORDER BY row_number() OVER (
                        PARTITION BY dst_label
                        ORDER BY (%(community)s AND dst_fields->'is_community' = 'true'::jsonb)
                                 DESC NULLS LAST, dst, src, type
                    ), dst_label
                    LIMIT 49
                """, dict(ids=frontier, scope=self._search_scope, community=prefer_community_resources,
                          ages=ages + ["全园"] if ages else None))
                frontier = []
                for row in await cur.fetchall():
                    relation = {"src": row.pop("src"), "type": row.pop("type"), "dst": row["id"]}
                    if add_citation(result, seen, row, self._search_scope, relation):
                        frontier.append(row["id"])
            return result

    @asynccontextmanager
    async def _matches(self, query, label, limit, ages=None, *, context=False):
        if self._search_scope not in ("live", "demo"):
            raise PermissionError("未启用知识检索")
        vector = None
        fallback = "encoder_unavailable"
        # One inference per process. Never hold a database connection while queued.
        if self._encoder_socket and not self._encoding.locked():
            async with self._encoding:
                try:
                    vector = await asyncio.wait_for(query_vector(self._encoder_socket, query), timeout=3)
                    fallback = None
                except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                    pass
        async with self._transaction() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("""
                WITH candidates AS MATERIALIZED (
                    SELECT id, label, name, fields, id=%(q)s AS by_id, lower(name) = lower(%(q)s) AS exact,
                           strpos(lower(name), lower(%(q)s)) > 0 AS title,
                           id=%(q)s OR strpos(lower(body), lower(%(q)s)) > 0 AS literal,
                           1 - (embedding <=> %(vector)s::vector) AS similarity
                    FROM public.kg_ai_current
                    WHERE scope=%(scope)s AND (%(label)s::text IS NULL OR label=%(label)s)
                      AND (%(ages)s::text[] IS NULL OR fields->'age_group' ?| %(ages)s::text[])
                ), ranked AS (
                    SELECT id, label, name, fields, CASE
                        WHEN literal AND similarity >= 0.50 THEN 'both'
                        WHEN literal THEN 'keyword' ELSE 'semantic' END AS match
                    FROM candidates
                    WHERE literal OR similarity >= 0.50
                    ORDER BY by_id DESC, exact DESC, title DESC, literal DESC, similarity DESC NULLS LAST, id
                    LIMIT %(limit)s
                )
                SELECT (SELECT bool_and(similarity IS NULL) FROM candidates) AS pending,
                       coalesce(jsonb_agg(CASE WHEN %(context)s THEN to_jsonb(ranked)
                                                ELSE to_jsonb(ranked) - 'fields' END), '[]') AS nodes
                FROM ranked
            """, dict(q=query, vector=vector, scope=self._search_scope, label=label, limit=limit,
                      ages=ages, context=context))
            result = await cur.fetchone()
            if vector and result["pending"]:
                fallback = "index_pending"
            yield cur, {"nodes": result["nodes"], "mode": "keyword" if fallback else "hybrid",
                        "fallback": fallback}

    @validate_call
    async def get_node(self, node_id: Text) -> dict[str, object]:
        """按节点 ID 获取已共享的名称、类型和教学属性。查不到不能据此判断园内是否已发布。"""
        sql = ("SELECT id,name,label,subtype,props,base_version FROM public.kg_mcp_editable WHERE id=%s"
               if self._revisions else
               "SELECT id,name,label,subtype,fields AS props FROM public.kg_ai_current WHERE id=%s")
        found = await self._rows(sql, (node_id,))
        if not found:
            raise ValueError("未找到节点")
        return found[0]

    @validate_call
    async def related_nodes(self, node_id: Text, relation: Text | None = None, limit: Limit = 10) -> dict[str, list[dict]]:
        """列出直接关联的节点，方向为 src 到 dst。
        relation 可选 HAS_ACTIVITY、USES_RESOURCE、GOVERNED_BY、ALIGNS_WITH、
        SUPPORTED_BY、PART_OF、RELATED_TO、RESPONDS_TO、SUPPORTS_GOAL、FULFILLS_VISION。
        先从经验查 SUPPORTS_GOAL，再对所得目标查 RESPONDS_TO。间接关联仅供推断。
        """
        result = await self._rows("""
            SELECT src, src_name, src_label, type, dst, dst_name, dst_label
            FROM public.kg_ai_link WHERE (src = %(id)s OR dst = %(id)s)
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
        check_draft_size(graph)
        async with self._transaction(write=True, error=DRAFT_ERROR) as conn:
            labels, triples = await self._references(conn, author, nodes, edges)
            validate_additions(graph, labels, triples)
            return await self._store_draft(conn, author, draft_id, revision, graph)

    @staticmethod
    async def _references(conn, author, nodes, edges):
        node_ids = [n.get("id") for n in nodes]
        if not all(valid_id(key) for key in node_ids):
            raise ValueError("每个节点都需要有效 ID")
        if any(n.get("label") == "Case" for n in nodes):
            cases = await conn.execute("SELECT id,name FROM public.kg_ai_current WHERE label='Case'")
            ensure_distinct_cases(nodes, await cases.fetchall())
        # Only query well-formed IDs. Keep malformed edges in the graph so
        # validation can flag each affected row at its original position.
        endpoints = [e[k] for e in edges for k in ("from", "to") if valid_id(e.get(k))]
        ids = node_ids + endpoints
        edge_ids = [e["id"] for e in edges if valid_id(e.get("id"))]
        refs = await conn.execute("SELECT id,label,subtype FROM public.kg_ai_current WHERE id = ANY(%s)", (ids,))
        labels = {key: (label, subtype) for key, label, subtype in await refs.fetchall()}
        missing = set(endpoints).difference(node_ids, labels)
        if missing:
            # Approved drafts outlive undo and deletion. Only the current
            # intersection can supply a reference, never private node content.
            own = await conn.execute("""
                SELECT id, label, subtype FROM public.kg_mcp_current_additions
                WHERE author=%s AND id=ANY(%s)
            """, (author, list(missing)))
            labels.update({key: (label, subtype) for key, label, subtype in await own.fetchall()})
        triples = await conn.execute("""
            SELECT id,type,src,dst FROM public.kg_ai_link
            WHERE id = ANY(%s) OR (src = ANY(%s) AND dst = ANY(%s))
        """, (edge_ids, ids, ids))
        return labels, await triples.fetchall()

    @validate_call
    async def validate_draft(self, draft_id: DraftId, nodes: list[dict], edges: list[dict],
                             revision: Revision = 0) -> dict[str, object]:
        author = self._author()
        graph = {"nodes": nodes, "edges": edges}
        issues = []
        try:
            check_draft_size(graph)
            async with self._transaction(error=DRAFT_ERROR) as conn:
                cursor = await conn.execute("""
                    SELECT revision, status, graph ? 'updates' FROM public.kg_mcp_draft
                    WHERE author=%s AND draft_id=%s
                """, (author, draft_id))
                current = await cursor.fetchone()
                if current != ((revision, "pending", False) if revision else None):
                    issues.append({"code": "conflict", "message": "稿号或版本冲突，请用 list_drafts 核对"})
                labels, triples = await self._references(conn, author, nodes, edges)
                issues.extend(dict(issue, code="invalid") for issue in addition_issues(graph, labels, triples))
        except DuplicateCase as error:
            issues.append({"code": "duplicate_case", "message": str(error)})
        except ValueError as error:
            issues.append({"code": "oversize" if isinstance(error, DraftTooLarge) else "invalid",
                           "message": str(error)})
        return {"draft_id": draft_id, "valid": not issues, "issues": issues,
                "notice": "预检不保存稿件。仅核对可引用的资料，正式发布时仍需人工核对最新图谱和必填字段。"}

    @validate_call
    async def propose_revision(self, draft_id: DraftId, updates: list[dict],
                               revision: Revision = 0) -> dict[str, object]:
        author = self._author()
        if not self._revisions or not self._search_scope:
            raise PermissionError("未开通修订")
        graph = {"nodes": [], "edges": [], "updates": updates}
        check_draft_size(graph)
        ids = revision_ids(graph)
        async with self._transaction(write=True, error=DRAFT_ERROR) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(EDITABLE_SQL, (self._search_scope, ids))
            revision_diff(updates, await cur.fetchall())
            return await self._store_draft(conn, author, draft_id, revision, graph)

    @staticmethod
    async def _store_draft(conn, author, draft_id, revision, graph):
        if revision:
            cur = await conn.execute("""
                UPDATE public.kg_mcp_draft SET graph=%s, revision=revision+1, updated_at=now()
                WHERE author=%s AND draft_id=%s AND revision=%s AND status='pending'
                  AND (graph ? 'updates') = %s
                RETURNING revision
            """, (Jsonb(graph), author, draft_id, revision, "updates" in graph))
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
                          limit: Limit = 10, summary_only: bool = False) -> dict[str, object]:
        author = self._author()
        async with self._transaction(error=DRAFT_ERROR) as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("""
                SELECT id,draft_id,revision,status,graph FROM public.kg_mcp_draft
                WHERE author=%s AND status=%s AND id>%s ORDER BY id LIMIT %s
            """, (author, status, after, limit + int(summary_only)))
            drafts = await cur.fetchall()
            if not summary_only:
                return {"drafts": drafts}
            rows = drafts[:limit]
            for row in rows:
                graph = row.pop("graph")
                row["nodes"] = [{"id": n["id"], "label": n["label"]} for n in graph["nodes"]]
                row["edges"] = [{k: e[k] for k in ("id", "type", "from", "to")} for e in graph["edges"]]
                row["revision_targets"] = [u["id"] for u in graph.get("updates", [])]
            return {"drafts": rows, "next_after": rows[-1]["id"] if len(drafts) > limit else None,
                    "notice": "仅含本人已保存的历史稿件，不代表当前图谱。未保存的关系请从原对话或备份找回。"}

    @validate_call
    async def list_versions(self, before: After = 0, limit: Limit = 10) -> dict[str, object]:
        rows = await self._rows("""
            SELECT id,recorded,source,counts,status,undone_by
            FROM public.kg_version_summary WHERE scope=%s AND author=%s AND id<%s
            ORDER BY id DESC LIMIT %s
        """, (self._search_scope, self._author(), before or 2**63-1, limit+1))
        return {"versions": rows[:limit], "next_before": rows[limit-1]["id"] if len(rows) > limit else None}

    @validate_call
    async def request_undo(self, version: After) -> dict[str, object]:
        async with self._transaction(write=True, error="撤销申请暂不可用，请核对申请状态") as conn:
            cur = await conn.execute("SELECT public.kg_request_undo(%s,%s,%s)",
                                     (self._search_scope, self._author(), version))
            if not (await cur.fetchone())[0]:
                raise ValueError("无法申请，请核对本人的版本及申请状态")
            return {"status": "pending"}
