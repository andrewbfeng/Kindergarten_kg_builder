"""Selective undo on a disposable database. Use the real publication and sharing paths."""
import hashlib
import os

import pytest

import webapp
from conftest import ROOT, kg
from test_ai_relationships import upgraded
from test_ai_sharing import API, app, batch, rows
from test_reviews import DRAFT, PATH, decision, issue, login, mcp, school

GRAPH = "/api/graph"
HISTORY = "/api/history"
SQL = (ROOT / "db/graph_history.sql")


@pytest.fixture
def site(upgraded, monkeypatch):
    monkeypatch.setenv("KG_GRAPH_HISTORY", "live")
    with kg.connect() as conn:
        conn.execute(SQL.read_text())
        conn.execute(SQL.read_text())
        conn.execute("TRUNCATE kg_graph_version, kg_undo_request")
    return webapp.create_app()


def call(client, action="list", code=200, **data):
    response = client.post(HISTORY, json=dict(action=action, **data))
    assert response.status_code == code, response.get_data(as_text=True)[:120]
    return response.json


def add(client, *nodes, edges=()):
    data = client.get(GRAPH).json
    data["graph"]["nodes"].extend(nodes)
    data["graph"]["edges"].extend(edges)
    assert client.put(GRAPH, json=data).status_code == 200


def publish(teacher, reviewer):
    token = issue(teacher)
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    [draft] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(draft)).status_code == 200
    return token


def test_history_records_real_writes_and_mcp_publication_only(site):
    a, b, owner = [login(site, name) for name in ("T01", "T02", "OWNER")]
    assert 'data-history="true"' in a.get("/").text
    data = a.get(GRAPH).json
    assert a.put(GRAPH, json=data).status_code == 200
    assert call(a)["versions"] == []
    publish(a, owner)
    assert a.put(GRAPH, json=data).status_code == 409
    add(b, {"id":"cloth", "label":"Resource", "props":{"name":"棉布"}})
    history = call(owner)
    assert history["started"] and len(history["versions"]) == 2
    web, review = history["versions"]
    assert web["actor"] == "T02" and web["source"] == "web"
    assert review["author"] == "T01" and review["actor"] == "OWNER"
    assert review["draft_id"] == "rain-plan" and review["revision"] == 1
    assert review["counts"]["nodes"]["added"] == review["counts"]["edges"]["added"] == 1
    assert call(owner, query="rain")["versions"] == [review]
    assert call(owner, query="T02")["versions"] == [web]
    assert call(a)["versions"] == [review]
    assert call(b)["versions"] == [web]
    assert call(owner, before=web["id"])["versions"] == [review]
    assert call(owner, day="2000-01-01")["versions"] == []


def preview(owner, vid):
    return call(owner, "preview", id=vid)


def undo(owner, vid, code=200):
    plan = preview(owner, vid)
    return call(owner, "undo", code, id=vid, token=plan["token"])


def test_selective_undo_and_redo_keep_other_writes_and_invalidate_sharing(site):
    a, b, owner = [login(site, name) for name in ("T01", "T02", "OWNER")]
    token = publish(a, owner)
    vid = call(a)["versions"][0]["id"]
    add(b, {"id":"cloth", "label":"Resource", "props":{"name":"棉布"}})
    assert owner.post(API, json=batch([rows(owner)["rain"], rows(owner)["cloth"]])).status_code == 200
    stable = rows(owner)["cloth"]
    assert not mcp(token, "get_node", node_id="rain")["isError"]
    plan = preview(owner, vid)
    assert not plan["conflicts"] and plan["sharing"]["nodes"] == ["rain"]
    assert plan["changes"]["edges"]["rain-music"][1]["from"] == "rain"
    assert "rain" in rows(owner)
    result = call(owner, "undo", id=vid, token=plan["token"])
    call(owner, "undo", 409, id=vid, token=plan["token"])
    assert "rain" not in rows(owner) and rows(owner)["cloth"] == stable
    assert mcp(token, "get_node", node_id="rain")["isError"]
    assert call(owner)["versions"][0]["undo_of"] == vid
    undo(owner, result["id"])
    assert rows(owner)["rain"]["status"] == "internal"
    assert rows(owner)["cloth"] == stable
    assert mcp(token, "get_node", node_id="rain")["isError"]
    assert "rain-music" in owner.get(GRAPH).text


def test_dependency_conflict_stale_preview_and_transaction_rollback(site):
    teacher, owner = login(site, "T01"), login(site, "OWNER")
    publish(teacher, owner)
    vid = call(teacher)["versions"][0]["id"]
    plan = preview(owner, vid)
    add(owner, edges=[{"id":"later","type":"USES_RESOURCE","from":"rain","to":"rs-sink"}])
    call(owner, "undo", 409, id=vid, token=plan["token"])
    conflict = preview(owner, vid)
    assert "later" in str(conflict["conflicts"]) and not conflict["token"]
    call(owner, "undo", 409, id=vid, token=plan["token"])
    assert "rain" in rows(owner)
    undo(owner, call(owner)["versions"][0]["id"])
    assert not preview(owner, vid)["conflicts"]
    with kg.connect() as conn:
        conn.execute("ALTER TABLE kg_graph_version ADD CONSTRAINT fail CHECK (source <> 'undo') NOT VALID")
    try:
        undo(owner, vid, 503)
        assert "rain" in rows(owner)
    finally:
        with kg.connect() as conn:
            conn.execute("ALTER TABLE kg_graph_version DROP CONSTRAINT fail")


def test_deleted_node_and_edges_recover_but_do_not_reshare(site):
    owner = login(site, "OWNER")
    data = owner.get(GRAPH).json
    graph = data["graph"]
    before = owner.get(GRAPH).json["graph"]
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] != "cs-nap"]
    graph["edges"] = [e for e in graph["edges"] if "cs-nap" not in (e["from"], e["to"])]
    assert owner.put(GRAPH, json=data).status_code == 200
    vid = call(owner)["versions"][0]["id"]
    undo(owner, vid)
    assert owner.get(GRAPH).json["graph"] == before
    assert rows(owner)["cs-nap"]["status"] == "internal"
    add(owner, {"id":"new","label":"Resource","props":{"name":"旧值"}})
    original = call(owner)["versions"][0]["id"]
    data = owner.get(GRAPH).json
    next(n for n in data["graph"]["nodes"] if n["id"] == "new")["props"]["name"] = "新值"
    assert owner.put(GRAPH, json=data).status_code == 200
    assert preview(owner, original)["conflicts"]
    undo(owner, call(owner)["versions"][0]["id"])
    assert rows(owner)["new"]["name"] == "旧值"


def test_approval_separation_and_no_foreign_preview(site):
    teacher, other, reviewer, owner = [login(site, a) for a in ("T01", "T02", "T03", "OWNER")]
    publish(teacher, reviewer)
    vid = call(teacher)["versions"][0]["id"]
    call(other, "preview", 404, id=vid)
    call(other, "request", 404, id=vid)
    call(teacher, "undo", 403, id=vid)
    call(teacher, "request", id=vid)
    call(teacher, "approve", 403, id=vid)
    call(reviewer, "undo", 403, id=vid)
    assert call(reviewer)["versions"][0]["status"] == "pending"
    call(reviewer, "approve", id=vid)
    assert "rain" in rows(owner)
    assert call(owner)["versions"][0]["reviewer"] == "T03"
    undo(owner, vid)
    assert "rain" not in rows(owner)


def test_history_mcp_summary_only_and_no_execution(site, monkeypatch):
    monkeypatch.setenv("KG_AGENT_CLIENTS", "live")
    with kg.connect() as conn:
        conn.execute((ROOT / "db/agent_clients.sql").read_text())
        conn.execute("TRUNCATE kg_agent_client")
    teacher = login(webapp.create_app(), "T01")
    add(teacher, {"id":"hidden-record","label":"Resource","props":{"name":"未公开资料"}})
    vid = call(teacher)["versions"][0]["id"]
    for access in ("read", "drafts", "write"):
        token = teacher.post("/api/agent-clients", json={"access":access,"name":access,"days":3}).json["token"]
        tools = {t["name"] for t in mcp(token)["tools"]}
        assert ("list_versions" in tools) == (access != "read")
        assert ("request_undo" in tools) == (access == "write")
        assert "undo" not in tools
        if access != "read":
            response = mcp(token, "list_versions")
            assert "structuredContent" in response, response
            result = response["structuredContent"]
            assert result["versions"][0]["id"] == vid
            assert "hidden-record" not in str(result) and "未公开" not in str(result)
    other = issue(login(site, "T02"))
    assert not mcp(other, "list_versions")["structuredContent"]["versions"]
    assert mcp(other, "request_undo", version=vid)["isError"]
    assert mcp(token, "request_undo", version=vid)["structuredContent"]["status"] == "pending"
    assert "hidden-record" in teacher.get(GRAPH).text
    call(login(site, "T03"), "reject", id=vid)
    assert call(teacher)["versions"][0]["status"] == "rejected"


def test_revision_and_relation_only(site, monkeypatch):
    monkeypatch.setenv("KG_MCP_REVISIONS", "live")
    with kg.connect() as conn:
        conn.execute((ROOT / "db/mcp_revisions.sql").read_text())
    enabled = webapp.create_app()
    owner, teacher = login(enabled, "OWNER"), login(enabled, "T01")
    token = issue(teacher)
    before = teacher.get(GRAPH).json["graph"]
    base = mcp(token, "get_node", node_id="cs-nap")["structuredContent"]["base_version"]
    assert not mcp(token, "propose_revision", draft_id="edit",
                   updates=[dict(id="cs-nap", base_version=base, props={"purpose":"观察新主题"})])["isError"]
    [draft] = owner.get(PATH).json["drafts"]
    assert owner.post(PATH, json=decision(draft, "approve_revision")).status_code == 200
    [version] = call(teacher)["versions"]
    assert version["source"] == "revision"
    undo(owner, version["id"])
    assert owner.get(GRAPH).json["graph"] == before
    assert mcp(token, "get_node", node_id="cs-nap")["isError"]
    edge = {"id":"new-link","type":"USES_RESOURCE","from":"cs-blocks","to":"rs-sink"}
    assert not mcp(token, "save_draft", draft_id="link", nodes=[], edges=[edge])["isError"]
    [draft] = owner.get(PATH).json["drafts"]
    assert owner.post(PATH, json=decision(draft)).status_code == 200
    undo(owner, call(owner)["versions"][0]["id"])
    assert owner.get(GRAPH).json["graph"] == before


def test_demo_history_key_and_scope(site, monkeypatch):
    from conftest import share_sample
    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("needs disposable demo database")
    assert demo != kg.DSN
    key = "K" * 43
    monkeypatch.setenv("KG_AI_DEMO_KEY_SHA256", hashlib.sha256(key.encode()).hexdigest())
    for name in ("KG_GRAPH_HISTORY", "KG_MCP_SCOPE", "KG_AI_SHARING"):
        monkeypatch.setenv(name, "demo")
    with monkeypatch.context() as temp:
        temp.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
        with kg.connect() as conn:
            conn.execute("TRUNCATE kg_node CASCADE")
            share_sample(conn, "demo")
            for path in ("ai_sharing", "ai_relationships", "graph_history"):
                conn.execute((ROOT / f"db/{path}.sql").read_text())
            conn.execute("TRUNCATE kg_graph_version, kg_undo_request")
    try:
        instance = webapp.create_app()
        demo_user = login(instance, "DEMO")
        call(login(instance, "OWNER"), code=404)
        add(demo_user, {"id":"demo-only","label":"Resource","props":{"name":"白布"}})
        call(demo_user, code=403)
        vid = call(demo_user, key=key)["versions"][0]["id"]
        token = call(demo_user, "preview", id=vid, key=key)["token"]
        call(demo_user, "undo", 403, id=vid, token=token, key="wrong")
        call(demo_user, "undo", id=vid, token=token, key=key)
        assert call(login(site, "OWNER"))["versions"] == []
    finally:
        import psycopg
        with psycopg.connect(demo) as conn:
            conn.execute("DROP TABLE kg_ai_edge_access CASCADE")
            conn.execute((ROOT / "db/ai_search.sql").read_text())


def test_restoring_relation_does_not_link_to_reused_endpoint_id(site):
    owner = login(site, "OWNER")
    data = owner.get(GRAPH).json
    edge = data["graph"]["edges"].pop()
    assert owner.put(GRAPH, json=data).status_code == 200
    vid = call(owner)["versions"][0]["id"]
    data = owner.get(GRAPH).json
    graph = data["graph"]
    node = next(n for n in graph["nodes"] if n["id"] == edge["to"])
    graph["nodes"].remove(node)
    graph["edges"] = [e for e in graph["edges"] if node["id"] not in (e["from"], e["to"])]
    assert owner.put(GRAPH, json=data).status_code == 200
    add(owner, node)
    assert preview(owner, vid)["conflicts"]


def test_double_confirmation_and_changed_sharing(site):
    from concurrent.futures import ThreadPoolExecutor
    owner = login(site, "OWNER")
    add(owner, {"id":"test-link","label":"Resource","props":{"name":"棉布"}})
    vid = call(owner)["versions"][0]["id"]
    args = dict(action="undo", id=vid, token=preview(owner, vid)["token"])
    assert owner.post(API, json=batch([rows(owner)["test-link"]])).status_code == 200
    assert owner.post(HISTORY, json=args).status_code == 409
    args["token"] = preview(owner, vid)["token"]
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda client: client.post(HISTORY, json=args).status_code,
                              [owner, login(site, "OWNER")]))
    assert sorted(codes) == [200, 409]
    assert len(call(owner)["versions"]) == 2
