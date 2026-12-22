"""Owner-side review of one pinned graph. Never serve this file through MCP."""
import argparse
import json
import os
from pathlib import Path

import psycopg
from psycopg.rows import dict_row


def snapshot(conn, scope):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("""
            SELECT a.id, a.revision::text, a.audience, %s::text AS scope,
                   a.reviewed_revision IS DISTINCT FROM a.revision AND c.id IS NOT NULL
                   AND c.subtype IS DISTINCT FROM 'Human' AS eligible,
                   c.label, c.subtype, c.name, c.fields,
                   coalesce((SELECT jsonb_agg(jsonb_build_array(e.type, e.dst)
                                              ORDER BY e.type, e.dst)
                             FROM public.kg_edge e WHERE e.src=c.id), '[]') AS links
            FROM public.kg_ai_access a LEFT JOIN public.kg_ai_candidate c ON c.id=a.id
            ORDER BY a.id
        """, (scope,))
        return cur.fetchall()


def decide(conn, scope, audience, selected, current):
    # Compare the whole reviewed projection, including outgoing links. Replaying
    # an old file after a revoke must fail even if the graph did not change.
    available = {r["id"]: r for r in current}
    if not isinstance(selected, list) or not selected:
        raise ValueError("审查清单为空或格式错误")
    for row in selected:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or row != available.pop(row["id"], None)
                or (audience != "internal" and not row["eligible"])):
            raise ValueError("清单已过期、重复或包含禁止共享的内容，请重新审查")
        changed = conn.execute("""
            UPDATE public.kg_ai_access SET audience=%s, scope=%s, revision=gen_random_uuid(),
                teaching_reviewed=true, role_name=NULL
            WHERE id=%s AND revision=%s
        """, (audience, None if audience == "internal" else scope, row["id"], row["revision"]))
        if changed.rowcount != 1:
            raise ValueError("版本冲突，请重新审查")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=("demo", "live"))
    parser.add_argument("action", choices=("review", "internal", "agent", "public"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    dsn = os.environ.get("KG_AI_ADMIN_DSN")
    if not dsn or not psycopg.conninfo.conninfo_to_dict(dsn).get("dbname"):
        raise ValueError("请指定目标库 KG_AI_ADMIN_DSN")
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        if conn.execute("SELECT scope FROM public.kg_ai_binding").fetchall() != [(args.scope,)]:
            raise ValueError("数据库范围不匹配")
        rows = snapshot(conn, args.scope)
        if args.action == "review":
            with os.fdopen(os.open(args.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                           "w", encoding="utf-8") as f:
                json.dump(rows, f, ensure_ascii=False, indent=2)
        else:
            selected = json.loads(args.file.read_text(encoding="utf-8"))
            decide(conn, args.scope, args.action, selected, rows)
            rows = selected
    print(args.scope, args.action, len(rows))


if __name__ == "__main__":
    try:
        main()
    except (psycopg.Error, OSError, ValueError):
        raise SystemExit("操作失败。请核对数据库、权限、文件和审查版本，再重新审查。") from None
