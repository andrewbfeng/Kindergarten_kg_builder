"""Version the published graph only. All mutations run under the graph writer lock."""
from datetime import date

import hashlib
import json

from flask import abort, current_app
from itsdangerous import BadData, URLSafeTimedSerializer
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import kg

KINDS = ("nodes", "edges")


def check_scope(conn, scope):
    rows = conn.execute("""
        SELECT h.scope,h.started FROM public.kg_history_start h
        JOIN public.kg_ai_binding b USING (scope)
    """).fetchall()
    if len(rows) != 1 or rows[0][0] != scope:
        abort(503)
    return rows[0][1].isoformat()


def index(graph, kind):
    return {item["id"]: item for item in graph[kind]}


def difference(before, after):
    changes = {}
    for kind in KINDS:
        old, new = index(before, kind), index(after, kind)
        changes[kind] = {k: [old.get(k), new.get(k)] for k in old.keys() | new.keys()
                         if old.get(k) != new.get(k)}
    return changes


def counts_for(changes):
    counts = {}
    for kind in KINDS:
        pairs = changes[kind].values()
        counts[kind] = dict(added=sum(a is None for a, b in pairs),
                            deleted=sum(b is None for a, b in pairs),
                            modified=sum(a is not None and b is not None for a, b in pairs))
    return counts


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def indexed(graph):
    return {kind: index(graph, kind) for kind in KINDS}


def record(cur, scope, before, actor, source, *, author=None, draft_id=None, revision=None,
           undo_of=None, restored_from=None):
    check_scope(cur.connection, scope)
    after = kg.read_graph(cur)
    changes = difference(before, after)
    affected = set()
    for delta in changes.values():
        affected.update(delta)
    if not affected:
        return None
    for pair in changes["edges"].values():
        for edge in filter(None, pair):
            affected.update((edge["from"], edge["to"]))
    cur.execute("""
        INSERT INTO public.kg_graph_version(actor,author,source,draft_id,revision,undo_of,counts,affected,
                                            changes,restored_from,parent_id,before_hash,after_hash)
        SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,max(id),%s,%s FROM public.kg_graph_version RETURNING id
    """, (actor, author or actor, source, draft_id, revision, undo_of, Jsonb(counts_for(changes)),
          sorted(affected), Jsonb(changes), restored_from, digest(indexed(before)), digest(indexed(after))))
    return cur.fetchone()[0]


def list_versions(conn, data, started, account, admin, reviewer):
    before = data.get("before", 2**63 - 1)
    query, day = data.get("query", ""), data.get("day", "")
    if (type(before) is not int or not 0 < before < 2**63 or not isinstance(query, str)
            or len(query) > 128 or not isinstance(day, str)):
        abort(400)
    try:
        day = date.fromisoformat(day) if day else None
    except ValueError:
        abort(400)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT v.id,v.actor,v.author,v.source,v.draft_id,v.revision,v.counts,v.recorded,v.undo_of,
                   v.restored_from,u.id AS undone_by,r.status,r.reviewer
            FROM public.kg_graph_version v
            LEFT JOIN public.kg_graph_version u ON u.undo_of=v.id
            LEFT JOIN public.kg_undo_request r ON r.version_id=v.id
            WHERE v.id < %s AND (%s OR v.author=%s OR (%s AND r.status='pending'))
              AND (%s='' OR %s IN (v.actor,v.author,v.draft_id) OR %s=ANY(v.affected))
              AND (%s::date IS NULL OR (v.recorded AT TIME ZONE 'Asia/Shanghai')::date=%s)
            ORDER BY v.id DESC LIMIT 21
        """, (before, admin, account, reviewer, query, query, query, day, day))
        rows = cur.fetchall()
    latest = conn.execute("SELECT max(id) FROM public.kg_graph_version").fetchone()[0] if admin else None
    return dict(started=started, versions=rows[:20], more=len(rows) > 20, admin=admin, reviewer=reviewer,
                latest=latest)


def inverse(cur, vid, changes, current):
    """Only touch the recorded IDs. Never let ON DELETE CASCADE remove a later link."""
    conflicts, target = [], {}
    for kind in KINDS:
        items = index(current, kind)
        for key, (before, after) in changes[kind].items():
            if items.get(key) != after:
                conflicts.append(f"{key} 已变化、被删除或 ID 已占用")
            if before is None:
                items.pop(key, None)
            else:
                items[key] = before
        target[kind] = list(items.values())

    # A restored link must not attach to a new object using the old ID.
    tracked = set(changes["nodes"])
    for before, _ in changes["edges"].values():
        if before:
            tracked.update((before["from"], before["to"]))
    cur.execute("""
        SELECT v.id FROM public.kg_graph_version v WHERE v.id > %s
        AND (v.changes->'nodes' ?| %s OR v.changes->'edges' ?| %s) ORDER BY v.id LIMIT 10
    """, (vid, list(tracked), list(changes["edges"])))
    conflicts.extend(f"V{row[0]} 后续改动过相关对象或端点" for row in cur.fetchall())
    return target, conflicts


def check_target(cur, target, changes, conflicts, valid_graph):
    removing = [k for k, pair in changes["nodes"].items() if pair[0] is None]
    if removing:
        cur.execute("SELECT DISTINCT node_id FROM public.kg_chunk WHERE node_id=ANY(%s)", (removing,))
        conflicts.extend(f"{row[0]} 含文档分块，需人工核对" for row in cur.fetchall())
    ids = {n["id"] for n in target["nodes"]}
    for e in target["edges"]:
        for key in (e["from"], e["to"]):
            if key not in ids:
                conflicts.append(f"关系 {e['id']} 仍需节点 {key}")
    if not conflicts and not valid_graph(target):
        conflicts.append("关系重复或与当前本体不兼容")
    if len(json.dumps(dict(graph=target, version="0"*64), ensure_ascii=False).encode()) > current_app.config["MAX_CONTENT_LENGTH"]:
        conflicts.append("操作后图谱超过网站容量")


def consistent_delta(delta, counts):
    if not isinstance(delta, dict) or set(delta) != set(KINDS) or not any(delta.values()):
        return False
    for entries in delta.values():
        if not isinstance(entries, dict):
            return False
        for key, pair in entries.items():
            if not isinstance(pair, list) or len(pair) != 2 or pair[0] == pair[1]:
                return False
            for item in pair:
                if item is not None and (not isinstance(item, dict) or item.get("id") != key):
                    return False
    return counts_for(delta) == counts


def restore_target(conn, current, vid, latest):
    """Walk back through later versions, stopping AFTER the selected operation."""
    items = indexed(current)
    expected_hash = digest(items)
    expected, later = latest, 0
    # Stream potentially large deltas instead of fetching all history into memory.
    with conn.cursor(name="history_replay") as versions:
        versions.itersize = 4
        versions.execute("""
            SELECT id, parent_id, before_hash, after_hash, changes, counts
            FROM public.kg_graph_version WHERE id >= %s ORDER BY id DESC
        """, (vid,))
        for version, parent, before, after, delta, counts in versions:
            if version != expected or (after is None) != (before is None):
                break
            if after is not None and expected_hash != after:
                break
            if not consistent_delta(delta, counts) or any(
                items[k].get(key) != pair[1] for k in KINDS for key, pair in delta[k].items()
            ):
                break
            # Verify the reconstructed graph at the target or the legacy boundary.
            if (version == vid or after is None) and expected_hash and digest(items) != expected_hash:
                break
            if version == vid:
                return {k:list(items[k].values()) for k in KINDS}, later, []
            for kind in KINDS:
                for key, (old, _) in delta[kind].items():
                    if old is None:
                        items[kind].pop(key, None)
                    else:
                        items[kind][key] = old
            expected_hash = before
            # Legacy versions lack parent links. Refuse gaps, even sequence skips.
            expected = parent if after is not None else version - 1
            later += 1
    return current, 0, ["历史记录与图谱不一致或缺失，无法安全恢复。请联系管理员。"]


def sharing_impact(cur, changes):
    nodes, edges = list(changes["nodes"]), list(changes["edges"])
    cur.execute("SELECT id, revision, audience FROM public.kg_ai_status WHERE id=ANY(%s) ORDER BY id", (nodes,))
    affected = cur.fetchall()
    cur.execute("""
        SELECT id, revision, status FROM public.kg_ai_edge_status
        WHERE id=ANY(%s) OR src=ANY(%s) OR dst=ANY(%s) ORDER BY id
    """, (edges, nodes, nodes))
    links = cur.fetchall()
    return (dict(nodes=[k for k, _, a in affected if a in ("agent", "public")],
                 edges=[k for k, _, s in links if s in ("shared", "suspended")]), affected, links)


def handle(conn, data, scope, account, reviewer, valid_graph, apply_changes):
    action = data.get("action")
    admin = account in ("OWNER", "DEMO")
    restoring = action in ("preview_restore", "restore")
    if (restoring or action == "undo") and not admin:
        abort(403)
    conn.execute("SET LOCAL lock_timeout = '4s'")
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    if action in ("request", "approve", "reject", "undo", "restore"):
        conn.execute("LOCK TABLE kg_node, kg_edge IN SHARE ROW EXCLUSIVE MODE")
    started = check_scope(conn, scope)
    if action == "list":
        return list_versions(conn, data, started, account, admin, reviewer)
    vid = data.get("id")
    if type(vid) is not int or not 0 < vid < 2**63:
        abort(400)
    if action in ("approve", "reject") and not reviewer:
        abort(403)
    with conn.cursor() as cur:
        cur.execute("""
            SELECT v.author,v.changes,r.status,u.id,v.counts FROM public.kg_graph_version v
            LEFT JOIN public.kg_undo_request r ON r.version_id=v.id
            LEFT JOIN public.kg_graph_version u ON u.undo_of=v.id
            WHERE v.id=%s AND (%s OR v.author=%s OR (%s AND r.status='pending'))
        """, (vid, admin, account, reviewer))
        row = cur.fetchone()
        if not row:
            abort(404)
        author, changes, status, undone, counts = row
        if not restoring and not consistent_delta(changes, counts):
            abort(409)
        if action == "detail":
            return dict(changes=changes)
        if undone and action != "preview" and not restoring:
            abort(409)
        if action == "request":
            if author != account:
                abort(404)
            cur.execute("SELECT public.kg_request_undo(%s,%s,%s)", (scope, account, vid))
            if not cur.fetchone()[0]:
                abort(409)
            return {"status": "pending"}
        if action in ("approve", "reject"):
            if author == account and account != "DEMO":
                abort(403)
            status = "approved" if action == "approve" else "rejected"
            cur.execute("""
                UPDATE public.kg_undo_request SET status=%s,reviewer=%s,decided=now()
                WHERE version_id=%s AND status='pending'
            """, (status, account, vid))
            if not cur.rowcount:
                abort(409)
            return {"status": status}
        if action not in ("preview", "undo") and not restoring:
            abort(400)
        current = kg.read_graph(cur)
        cur.execute("SELECT max(id) FROM public.kg_graph_version")
        latest, later = cur.fetchone()[0], None
        if restoring:
            target, later, conflicts = restore_target(conn, current, vid, latest)
            changes = difference(target, current)
            if not conflicts and not any(changes.values()):
                conflicts.append("当前图谱已与该版本一致。")
        else:
            target, conflicts = inverse(cur, vid, changes, current)
            if undone:
                conflicts.append(f"已由 V{undone} 撤销")
        check_target(cur, target, changes, conflicts, valid_graph)
        sharing, nodes, edges = sharing_impact(cur, changes)
        fingerprint = digest([scope, account, started, vid, latest, status, current, changes, nodes, edges])
        signer = URLSafeTimedSerializer(current_app.secret_key, salt="graph-restore" if restoring else "graph-undo")
        allowed = admin and not conflicts and (restoring or status in (None, "approved"))
        totals = {k: [len(current[k]), len(target[k])] for k in KINDS}
        remove_all = bool(current["nodes"]) and all(
            n["id"] in changes["nodes"] and changes["nodes"][n["id"]][0] is None for n in current["nodes"]
        )
        if action in ("preview", "preview_restore"):
            return dict(changes=changes, conflicts=conflicts, sharing=sharing, totals=totals, remove_all=remove_all,
                        latest=latest, later=later,
                        token=signer.dumps(fingerprint) if allowed else None)
        if remove_all and data.get("confirm_remove_all") is not True:
            abort(409)
        if not allowed or not isinstance(data.get("token"), str):
            abort(409)
        try:
            if signer.loads(data["token"], max_age=300) != fingerprint:
                abort(409)
        except BadData:
            abort(409)
        apply_changes(cur, current, target)
        if restoring:
            new_id = record(cur, scope, current, account, "restore", restored_from=vid)
        else:
            new_id = record(cur, scope, current, account, "undo", undo_of=vid)
        actual = kg.read_graph(cur)
        if not new_id or any(index(actual, kind) != index(target, kind) for kind in KINDS):
            abort(409)
        return {"id": new_id}
