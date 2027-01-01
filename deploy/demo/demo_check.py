"""Read-only DEMO acceptance probes. Never log responses or database values."""
from http.client import HTTPSConnection
import json
import re

import psycopg

import demo_ops as ops

TOOLS = {"search_nodes", "get_node", "related_nodes", "search_knowledge", "get_teaching_context",
         "get_ontology", "save_draft", "list_drafts", "propose_revision", "validate_draft", "check_connection"}


def snapshot(c):
    with psycopg.connect(**ops.owner_connection(c)) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        if db.execute("SELECT scope FROM kg_ai_binding").fetchall() != [("demo",)]:
            raise RuntimeError("Unexpected scope")
        published = {i for i, in db.execute("SELECT id FROM kg_node")}
        candidates = {i for i, in db.execute("SELECT id FROM kg_ai_candidate")}
        access = set(db.execute("SELECT id,revision,audience,scope FROM kg_ai_access"))
        visible = {i: (label, name, fields) for i, label, name, fields in
                   db.execute("SELECT id,label,name,fields FROM kg_ai_current")}
        ready, = db.execute("SELECT count(embedding) FROM kg_ai_current").fetchone()
        links = set(db.execute("SELECT src,type,dst FROM kg_ai_link"))
        history = False
        if db.execute("SELECT to_regclass('public.kg_history_start') IS NOT NULL").fetchone()[0]:
            history = db.execute("SELECT scope FROM kg_history_start").fetchall() == [("demo",)]
        edge_access = None
        if db.execute("SELECT to_regclass('public.kg_ai_edge_access') IS NOT NULL").fetchone()[0]:
            edge_access = set(db.execute("SELECT id,revision,scope,src_revision,dst_revision FROM kg_ai_edge_access"))
    print(f"Published={len(published)} eligible={len(candidates)} shared={len(visible)} ready={ready}")
    approved = {i for i, _, audience, scope in access if audience in ("agent", "public") and scope == "demo"}
    if visible.keys() != candidates & approved or not candidates <= published:
        raise RuntimeError("Access mismatch")
    if not ready or ready != len(visible):
        raise RuntimeError("AI index not ready")
    return dict(history=history, visible=visible, hidden=published-visible.keys(), links=links, access=access, edge_access=edge_access)


def post(c, token, path, request, expected):
    if not re.fullmatch(r"kg_[A-Za-z0-9_-]{43}", token):
        raise ValueError("Missing DEMO token")
    conn = HTTPSConnection(c["site"], c["https_port"], timeout=12)
    try:
        conn.request("POST", path, json.dumps(request), {
            "Authorization": "Bearer " + token, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"})
        reply = conn.getresponse()
        if reply.status != expected:
            raise RuntimeError("MCP status mismatch")
        if expected == 200:
            return json.loads(reply.read(1024 * 1024))["result"]
    finally:
        conn.close()


def probe(state, case, rpc, access="write"):
    visible = state["visible"]
    if not case:
        case = min(i for i, row in visible.items() if row[0] == "Case")
    label, title, props = visible[case]
    request = dict(jsonrpc="2.0", id=1, method="tools/list")
    rpc("/mcp-live", request, 401)
    tools = rpc("/mcp", request, 200)["tools"]
    excluded = {"read": {"save_draft", "propose_revision", "list_drafts", "validate_draft"},
                "drafts": {"save_draft", "propose_revision", "validate_draft"}, "write": set()}[access]
    expected = TOOLS - excluded
    if state.get("history") and access != "read":
        expected.add("list_versions")
        if access == "write":
            expected.add("request_undo")
    if label != "Case" or {t["name"] for t in tools} != expected:
        raise RuntimeError("Wrong case or tool list")

    def call(name, negative=False, **arguments):
        result = rpc("/mcp", dict(request, method="tools/call",
                                  params=dict(name=name, arguments=arguments)), 200)
        if result.get("isError", False) != negative:
            raise RuntimeError("Unexpected tool result")
        if not negative:
            return result["structuredContent"]

    def nodes(rows):
        for row in rows:
            if row["id"] not in visible:
                raise RuntimeError("Unexpected node")
            kind, name, fields = visible[row["id"]]
            if (row["label"], row["name"], row.get("fields", fields)) != (kind, name, fields):
                raise RuntimeError("Unexpected projection")
        return {r["id"] for r in rows}

    node = call("get_node", node_id=case)
    if node["id"] != case or node["props"] != props or not node["base_version"]:
        raise RuntimeError("Wrong node")
    if state["hidden"]:
        call("get_node", negative=True, node_id=min(state["hidden"]))
    else:
        print("Internal node probe skipped (none)")
    edges = call("related_nodes", node_id=case)["edges"]
    exact = call("search_nodes", query=title, label="Case")
    hybrid = call("search_knowledge", query=title, label="Case")
    context = call("get_teaching_context", topic=title)
    for result in (hybrid, context):
        if result["mode"] != "hybrid" or result["fallback"]:
            raise RuntimeError("Degraded search")
    for rows in (exact["nodes"], hybrid["nodes"], context["cases"]):
        if case not in nodes(rows):
            raise RuntimeError("Case not found")
    for group in ("activities", "resources", "guidelines", "theories", "philosophies"):
        nodes(context[group])
    for edge in edges + context["relations"]:
        if (edge["src"], edge["type"], edge["dst"]) not in state["links"]:
            raise RuntimeError("Unexpected link")
    print(f"DEMO tools={len(tools)} reads=5 hybrid=ok cross=401 live-token=skipped")
