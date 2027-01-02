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
        call(demo_user, "undo", 409, id=vid, token=token, key=key)
        call(demo_user, "undo", id=vid, token=token, key=key, confirm_remove_all=True)
        call(demo_user, "preview_restore", 403, id=vid)
        plan = call(demo_user, "preview_restore", id=vid, key=key)
        call(demo_user, "restore", 403, id=vid, key="wrong", token=plan["token"])
        call(demo_user, "restore", id=vid, key=key, token=plan["token"])
        assert "demo-only" in demo_user.get(GRAPH).text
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


def test_view_changes_is_forward_and_counts_only_changed_ids(site):
    owner = login(site, "OWNER")
    original = owner.get(GRAPH).json["graph"]
    count = len(original["nodes"])
    assert count > 0
    add(owner, {"id": "cloth", "label": "Resource", "props": {"name": "棉布"}})
    [v] = call(owner)["versions"]
    vid = v["id"]
    detail = call(owner, "detail", id=vid)
    assert set(detail) == {"changes"}
    assert list(detail["changes"]["nodes"]) == ["cloth"]
    assert detail["changes"]["nodes"]["cloth"][0] is None
    plan = preview(owner, vid)
    assert plan["totals"]["nodes"] == [count + 1, count]
    assert plan["totals"]["edges"] == [len(original["edges"])] * 2
    assert not plan["remove_all"]
    assert len(owner.get(GRAPH).json["graph"]["nodes"]) == count + 1
    assert call(owner)["versions"] == [v]


def test_restore_uses_end_of_selected_version_and_preserves_previous_head(site):
    owner, teacher = login(site, "OWNER"), login(site, "T01")
    publish(teacher, owner)
    [first] = call(owner)["versions"]
    vid = first["id"]
    target = owner.get(GRAPH).json["graph"]
    stable = rows(owner)["rs-sink"]
    data = owner.get(GRAPH).json
    next(n for n in data["graph"]["nodes"] if n["id"] == "rain")["props"]["name"] = "新标题"
    assert owner.put(GRAPH, json=data).status_code == 200
    add(teacher, {"id":"new", "label":"Resource", "props":{"name":"新材料"}},
        edges=[{"id":"later","type":"USES_RESOURCE","from":"rain","to":"new"}])
    head = call(owner)["versions"][0]["id"]
    assert owner.post(API, json=batch([rows(owner)["rain"]])).status_code == 200
    current = owner.get(GRAPH).json["graph"]
    plan = call(owner, "preview_restore", id=vid)
    assert plan["latest"] == head and plan["later"] == 2
    assert plan["totals"]["nodes"] == [len(current["nodes"]), len(target["nodes"])]
    assert set(plan["changes"]["nodes"]) == {"new","rain"}
    assert list(plan["changes"]["edges"]) == ["later"]
    assert plan["sharing"]["nodes"] == ["rain"] and not plan["conflicts"]
    assert owner.get(GRAPH).json["graph"] == current
    restore = call(owner, "restore", id=vid, token=plan["token"])
    assert owner.get(GRAPH).json["graph"] == target
    assert rows(owner)["rain"]["status"] == "internal" and rows(owner)["rs-sink"] == stable
    history = call(owner)
    assert history["latest"] == restore["id"] and len(history["versions"]) == 4
    assert history["versions"][0]["restored_from"] == vid
    assert history["versions"][0]["source"] == "restore"
    assert not history["versions"][-1]["undone_by"]
    assert not call(owner, "preview_restore", id=restore["id"])["token"]
    back = call(owner, "preview_restore", id=head)
    call(owner, "restore", id=head, token=back["token"])
    assert owner.get(GRAPH).json["graph"] == current
    assert rows(owner)["rain"]["status"] == "internal"


def test_restore_requires_admin_specific_fresh_preview_and_intact_chain(site):
    owner, teacher, reviewer = [login(site, a) for a in ("OWNER","T01","T03")]
    add(teacher, {"id":"first","label":"Resource","props":{"name":"一"}})
    vid = call(owner)["versions"][0]["id"]
    add(owner, {"id":"second","label":"Resource","props":{"name":"二"}})
    call(reviewer, "detail", 404, id=vid)
    plan = call(owner, "preview_restore", id=vid)
    for user in (teacher, reviewer):
        call(user, "preview_restore", 403, id=vid)
        call(user, "restore", 403, id=vid, token=plan["token"])
    call(owner, "undo", 409, id=vid, token=plan["token"])
    call(owner, "restore", 409, id=vid, token=preview(owner,vid)["token"])
    add(teacher, {"id":"third","label":"Resource","props":{"name":"三"}})
    call(owner, "restore", 409, id=vid, token=plan["token"])
    plan = call(owner, "preview_restore", id=vid)
    assert plan["token"]
    # Simulate an out-of-band edit even to an object outside this delta.
    with kg.connect() as conn:
        conn.execute("""UPDATE kg_node SET props='{"name":"旁路改动"}' WHERE id='rs-sink'""")
    bad = call(owner, "preview_restore", id=vid)
    assert not bad["token"] and bad["conflicts"]
    call(owner, "restore", 409, id=vid, token=plan["token"])
    assert len(call(owner)["versions"]) == 3


def test_restore_import_deletions_and_protect_empty_target(site):
    owner = login(site, "OWNER")
    data = owner.get(GRAPH).json
    data.update(graph=dict(nodes=[],edges=[]), source="import")
    assert owner.put(GRAPH, json=data).status_code == 200
    empty_id = call(owner)["versions"][0]["id"]
    add(owner, {"id":"only","label":"Resource","props":{"name":"唯一节点"}})
    previous = call(owner)["versions"][0]["id"]
    plan = call(owner, "preview_restore", id=empty_id)
    assert plan["remove_all"] and plan["totals"]["nodes"] == [1,0]
    call(owner, "restore", 409, id=empty_id, token=plan["token"])
    call(owner, "restore", id=empty_id, token=plan["token"], confirm_remove_all=True)
    assert owner.get(GRAPH).json["graph"] == dict(nodes=[],edges=[])
    plan = call(owner, "preview_restore", id=previous)
    assert plan["totals"]["nodes"] == [0,1]
    call(owner, "restore", id=previous, token=plan["token"])
    assert "only" in rows(owner)


def test_restore_checks_legacy_chain_after_repeated_migration(site):
    owner = login(site, "OWNER")
    for name in ("a", "b", "c"):
        add(owner, {"id":name,"label":"Resource","props":{"name":name}})
    history = call(owner)
    newest, middle, oldest = [v["id"] for v in history["versions"]]
    with kg.connect() as db:
        db.execute("""ALTER TABLE kg_graph_version DROP COLUMN parent_id, DROP COLUMN restored_from,
                       DROP COLUMN before_hash, DROP COLUMN after_hash""")
        db.execute(SQL.read_text())
        db.execute(SQL.read_text())
    assert call(owner) == history
    plan = call(owner, "preview_restore", id=oldest)
    assert plan["later"] == 2 and plan["token"]
    with kg.connect() as db:
        db.execute("DELETE FROM kg_graph_version WHERE id=%s", (middle,))
    broken = call(owner, "preview_restore", id=oldest)
    assert broken["conflicts"] and not broken["token"]
    call(owner, "restore", 409, id=oldest, token=plan["token"])
    assert call(owner)["latest"] == newest
    # A malformed delta must produce a safe, readable conflict.
    with kg.connect() as db:
        db.execute("UPDATE kg_graph_version SET changes='{}' WHERE id=%s", (newest,))
    broken = call(owner, "preview_restore", id=oldest)
    assert broken["conflicts"] and not broken["token"]


def test_restore_expiry_failure_and_double_submit(site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from itsdangerous import TimestampSigner
    owner = login(site, "OWNER")
    add(owner, {"id":"v1","label":"Resource","props":{"name":"材料"}})
    vid = call(owner)["latest"]
    baseline = owner.get(GRAPH).json["graph"]
    add(owner, {"id":"v2","label":"Resource","props":{"name":"观察"}})
    before = owner.get(GRAPH).json["graph"]
    params = dict(action="restore", id=vid, token=call(owner,"preview_restore",id=vid)["token"])
    with monkeypatch.context() as m:
        now = TimestampSigner("test").get_timestamp()
        m.setattr(TimestampSigner,"get_timestamp",lambda self:now+301)
        call(owner, code=409, **params)
    with kg.connect() as db:
        db.execute("ALTER TABLE kg_graph_version ADD CONSTRAINT fail_restore CHECK (source <> 'restore') NOT VALID")
    try:
        call(owner, code=503, **params)
        assert owner.get(GRAPH).json["graph"] == before
    finally:
        with kg.connect() as db:
            db.execute("ALTER TABLE kg_graph_version DROP CONSTRAINT fail_restore")
    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(lambda client: client.post(HISTORY,json=params).status_code,
                              [owner, login(site,"OWNER")]))
    assert sorted(codes) == [200,409]
    assert owner.get(GRAPH).json["graph"] == baseline
    assert len(call(owner)["versions"]) == 3

def test_undone_approval_no_longer_supplies_private_endpoint(site):
    owner = login(site, "OWNER")
    token = publish(login(site, "T01"), owner)
    vid = call(owner)["versions"][0]["id"]
    link = dict(draft_id="link", nodes=[{"id":"act","label":"Activity","props":{"name":"观察"}}],
                edges=[{"id":"step","from":"rain","to":"act","type":"HAS_ACTIVITY"}])
    assert mcp(token, "validate_draft", **link)["structuredContent"]["valid"]
    assert not mcp(token, "save_draft", **link)["isError"]
    undo(owner, vid)
    assert mcp(token, "list_drafts", status="approved")["structuredContent"]["drafts"]
    for payload in (dict(link, revision=1), dict(link, draft_id="other")):
        report = mcp(token, "validate_draft", **payload)["structuredContent"]
        assert not report["valid"] and report["issues"][0]["index"] == 1
        assert "端点" in report["issues"][0]["message"]
        assert mcp(token, "save_draft", **payload)["isError"]
    [draft] = mcp(token, "list_drafts")["structuredContent"]["drafts"]
    assert draft["revision"] == 1 and draft["draft_id"] == "link"
    undo(owner, call(owner)["versions"][0]["id"])
    assert mcp(token, "validate_draft", **dict(link, revision=1))["structuredContent"]["valid"]
    assert mcp(token, "get_node", node_id="rain")["isError"]


def test_course_history_preserves_ids_and_domains(site, curriculum):
    owner = login(site, "OWNER")
    original = owner.get(GRAPH).json["graph"]
    add(owner, *curriculum["nodes"], edges=curriculum["edges"])
    expected = owner.get(GRAPH).json["graph"]
    undo(owner, call(owner)["versions"][0]["id"])
    assert owner.get(GRAPH).json["graph"] == original
    undo(owner, call(owner)["versions"][0]["id"])
    assert owner.get(GRAPH).json["graph"] == expected
