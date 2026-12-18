"""Shared teacher graph and isolated demo. Run behind the TLS reverse proxy."""
import hashlib
import json
import os
import re
import secrets
from datetime import timedelta
from threading import Lock

from flask import Flask, abort, redirect, request, session
from werkzeug.security import check_password_hash

import psycopg

import kg
import search_service


def version(graph):
    return hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()


def valid_graph(graph):
    if not isinstance(graph, dict):
        return False
    for kind in ("nodes", "edges"):
        items = graph.get(kind)
        if not isinstance(items, list):
            return False
        ids = set()
        for row in items:
            if not isinstance(row, dict):
                return False
            key = row.get("id")
            if not isinstance(key, str) or not re.fullmatch(r"[\w.-]{1,128}", key) or key in ids:
                return False
            ids.add(key)
            props = row.get("props", {})
            if not isinstance(props, dict):
                return False
            for field, value in props.items():
                if kind == "nodes" and (row.get("label"), field) in (
                    ("Case", "theme_network"), ("Resource", "is_community")
                ):
                    continue  # kg.validate checks these against the ontology.
                if not isinstance(value, str) and not (isinstance(value, list) and all(isinstance(t, str) for t in value)):
                    return False
            if kind == "nodes":
                if not isinstance(row.get("label"), str) or not isinstance(row.get("subtype"), (str, type(None))):
                    return False
                if not isinstance(props.get("name"), str) or not props["name"].strip():
                    return False
                spec = kg.ONTOLOGY["labels"].get(row["label"])
                if not spec:
                    return False
                for field in spec["properties"]:
                    value = props.get(field["key"])
                    multiple = field.get("multi") or field["type"] in ("tags", "mindmap")
                    if value is not None and isinstance(value, list) != bool(multiple):
                        return False
            elif not all(isinstance(row.get(k), str) for k in ("type", "from", "to")) or row["from"] == row["to"]:
                return False
    return not kg.validate(graph, draft=True)


def apply_changes(cur, old, new):
    changes = {}
    for kind in ("edges", "nodes"):
        before = {r["id"]: r for r in old[kind]}
        after = {r["id"]: r for r in new[kind]}
        changes[kind] = [r for k, r in after.items() if before.get(k) != r]
        if kind == "edges":
            cur.execute("DELETE FROM kg_edge WHERE id = ANY(%s)", ([k for k in before if before[k] != after.get(k)],))
        else:
            cur.execute("DELETE FROM kg_node WHERE id = ANY(%s)", (list(before.keys() - after.keys()),))
    kg.upsert_graph(cur, changes)


def create_app():
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=os.environ["KG_WEB_SECRET"], SESSION_COOKIE_SECURE=True,
                      SESSION_COOKIE_SAMESITE="Strict", PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                      SESSION_REFRESH_EACH_REQUEST=False, MAX_CONTENT_LENGTH=4 * 1024 * 1024)
    codes = json.loads(os.getenv("KG_ACCESS_HASHES", "{}"))
    if any(not re.fullmatch(r"T[0-9]{2,}|DEMO", key) for key in codes):
        raise ValueError("Invalid account name")
    demo_dsn = os.environ["KG_DEMO_DSN"] if "DEMO" in codes else None
    if "DEMO" in codes and not demo_dsn:
        raise ValueError("Demo database required")
    codes["OWNER"] = os.environ["KG_TEACHER_HASH"]
    stamps = {key: hashlib.sha256(value.encode()).hexdigest() for key, value in codes.items()}
    login_page = (kg.ROOT / "web/login.html").read_text()
    builder = (kg.ROOT / "builder/index.html").read_text().replace("<body>", '<body data-cloud="true">', 1)

    mcp_scope = os.getenv("KG_MCP_SCOPE")

    @app.before_request
    def protect():
        if request.method not in ("GET", "HEAD") and request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
            abort(403)
        account = session.get("account")
        if account not in stamps or session.get("stamp") != stamps[account]:
            session.clear()
        # Another tab may have logged into a different account since this page loaded.
        if request.path.startswith("/api/") and (not session.get("account") or
                request.headers.get("X-KG-Account", account) != account):
            abort(401)

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = ("default-src 'self'; script-src 'unsafe-inline'; "
            "style-src 'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def search_scope():
        return "demo" if session["account"] == "DEMO" else "live"

    @app.get("/")
    def index():
        account = session.get("account")
        if not account:
            return login_page
        flag = ' data-search="true"' if search_scope() in search_service.databases() else ""
        if mcp_scope == search_scope():
            flag += ' data-mcp="true"'
        return builder.replace('data-cloud="true"', f'data-cloud="true" data-account="{account}"{flag}', 1)

    @app.post("/login")
    def login():
        code = request.form.get("password", "").strip()
        prefix = code.partition("-")[0]
        account = prefix if prefix in codes else "OWNER"
        if not check_password_hash(codes[account], code):
            return login_page.replace("<!--error-->", "访问码不正确，请重试。"), 401
        session.clear()
        session.permanent = True
        session["account"] = account
        session["stamp"] = stamps[account]
        return redirect("/", 303)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect("/", 303)

    @app.route("/api/mcp-token", methods=["GET", "POST", "PUT", "DELETE"])
    def mcp_token():
        account = session["account"]
        if mcp_scope != search_scope():
            abort(404)
        if (request.headers.get("X-KG-Account") != account or
                request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            abort(403)
        database = demo_dsn if account == "DEMO" else kg.DSN
        try:
            with psycopg.connect(database, connect_timeout=3) as conn:
                conn.execute("SET LOCAL statement_timeout = '5s'")
                return manage_token(conn, account)
        except psycopg.Error:
            abort(503)

    def manage_token(conn, account):
        if request.method in ("GET", "HEAD"):
            row = conn.execute("""
                SELECT generation, suffix, created_at FROM public.kg_mcp_token WHERE account=%s
            """, (account,)).fetchone()
            return {"current": token_info(row) if row else None}
        # Compare and change in one statement so a stale tab cannot revoke a replacement.
        if request.method in ("PUT", "DELETE"):
            match = re.fullmatch(r'"([a-f0-9-]{36})"', request.headers.get("If-Match", ""))
            if not match:
                abort(409)
            generation = match[1]
        if request.method == "DELETE":
            removed = conn.execute("""
                DELETE FROM public.kg_mcp_token WHERE account=%s AND generation::text=%s
            """, (account, generation))
            if not removed.rowcount:
                abort(409)
            return "", 204

        token = "kg_" + secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        if request.method == "PUT":
            row = conn.execute("""
                UPDATE public.kg_mcp_token
                SET digest=%s, suffix=%s, generation=gen_random_uuid(), created_at=now()
                WHERE account=%s AND generation::text=%s RETURNING generation, suffix, created_at
            """, (digest, token[-4:], account, generation)).fetchone()
        else:
            row = conn.execute("""
                INSERT INTO public.kg_mcp_token (account, digest, suffix) VALUES (%s, %s, %s)
                ON CONFLICT (account) DO NOTHING RETURNING generation, suffix, created_at
            """, (account, digest, token[-4:])).fetchone()
        if not row:
            abort(409)
        return {"current": token_info(row), "token": token}, 201

    def token_info(row):
        return {"generation": str(row[0]), "suffix": row[1], "created_at": row[2].isoformat()}

    # Reserve the other Gunicorn thread in each worker for ordinary web requests.
    search_slot = Lock()

    @app.post("/api/search")
    def search():
        scope = search_scope()
        if scope in search_service.databases():
            data = request.get_json()
            query = data.get("q") if isinstance(data, dict) else None
            if not isinstance(query, str) or not query.strip() or len(query) > 256:
                abort(400)
            if search_slot.acquire(blocking=False):
                try:
                    return {"ids": search_service.lookup(scope, query.strip()), "available": True}
                except (OSError, ValueError):
                    pass  # missing socket, timeout or incomplete reply
                finally:
                    search_slot.release()
        return {"ids": [], "available": False}

    @app.route("/api/graph", methods=["GET", "PUT"])
    def graph():
        writing = request.method == "PUT"
        if writing:
            data = request.get_json()
            if not isinstance(data, dict) or not valid_graph(data.get("graph")):
                abort(400)
        account = session["account"]
        database = demo_dsn if account == "DEMO" else kg.DSN
        with psycopg.connect(database) as conn, conn.cursor() as cur:
            if writing:
                cur.execute("SET LOCAL lock_timeout = '4s'")
                cur.execute("LOCK TABLE kg_node, kg_edge IN SHARE ROW EXCLUSIVE MODE")
            else:
                cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            current = kg.read_graph(cur)
            tag = version(current)
            if not writing:
                if request.if_none_match.contains(tag):
                    return "", 304
                return {"graph": current, "version": tag}, 200, {"ETag": f'"{tag}"'}
            if data.get("version") != tag:
                return {"error": "conflict"}, 409
            if account.startswith("T") and len(current["nodes"]) > 1 and not data["graph"]["nodes"]:
                abort(403)
            apply_changes(cur, current, data["graph"])
            return {"version": version(kg.read_graph(cur))}

    return app
