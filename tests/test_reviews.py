"""End-to-end review workflow on disposable PostgreSQL databases only."""
import argparse
import asyncio
import json
import os
import secrets

import httpx
import psycopg
import pytest
from werkzeug.security import generate_password_hash

import kg_mcp
import webapp
from conftest import ROOT, SAMPLE_PATH, kg, share, share_sample

CASE = {"id": "rain", "label": "Case", "props": {"name": "雨滴观察", "purpose": "体验自然"}}
EDGE = {"id": "rain-music", "type": "USES_RESOURCE", "from": "rain", "to": "rs-music"}
DRAFT = {"draft_id": "rain-plan", "nodes": [CASE], "edges": [EDGE]}
PATH = "/api/reviews"


@pytest.fixture
def school(monkeypatch):
    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("needs disposable PostgreSQL")
    monkeypatch.setattr(kg, "DSN", dsn)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    with psycopg.connect(dsn) as conn:
        conn.execute((ROOT / "db/mcp_tokens.sql").read_text())
        conn.execute((ROOT / "db/mcp_drafts.sql").read_text())
        conn.execute("TRUNCATE kg_mcp_token, kg_mcp_draft")
        share_sample(conn)
    monkeypatch.setenv("KG_WEB_SECRET", secrets.token_hex())
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("owner"))
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({
        name: generate_password_hash(name + "-test") for name in ("T01", "T02", "T03", "DEMO")
    }))
    monkeypatch.setenv("KG_DEMO_DSN", os.getenv("KG_TEST_DEMO_DSN", "dbname=unused"))
    monkeypatch.setenv("KG_MCP_DSN", dsn)
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    monkeypatch.setenv("KG_MCP_DRAFTS", "live")
    monkeypatch.setenv("KG_REVIEWERS", "T03")
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)
    return webapp.create_app()


def login(app, name):
    client = app.test_client()
    assert client.post("/login", data={"password": "owner" if name == "OWNER" else name+"-test"}).status_code == 303
    client.environ_base["HTTP_X_KG_ACCOUNT"] = name
    return client


def issue(client):
    return client.post("/api/mcp-token").json["token"]


async def invoke(http, token, tool=None, **args):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    if tool:
        body.update(method="tools/call", params={"name": tool, "arguments": args})
    response = await http.post("/mcp", headers={"Authorization": "Bearer " + token,
                               "Accept": "application/json, text/event-stream"}, json=body)
    assert response.status_code == 200, response.status_code
    return response.json()["result"]


def mcp(token, tool=None, **args):
    async def run():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
        ) as http:
            return await invoke(http, token, tool, **args)

    return asyncio.run(run())


def test_durable_private_draft_with_revision_and_no_public_visibility(school):
    teacher = login(school, "T01")
    a, b = issue(teacher), issue(login(school, "T02"))
    tools = {t["name"]: t["annotations"]["readOnlyHint"] for t in mcp(a)["tools"]}
    assert tools["save_draft"] is False and tools["list_drafts"] is True
    assert "approve" not in tools
    result = mcp(a, "save_draft", **DRAFT)
    assert not result["isError"], result["content"]
    saved = result["structuredContent"]
    assert saved["revision"] == 1 and saved["status"] == "pending"
    assert mcp(a, "save_draft", **DRAFT)["isError"]
    assert mcp(b, "save_draft", **DRAFT, revision=1)["isError"]
    assert mcp(b, "list_drafts")["structuredContent"]["drafts"] == []
    edited = dict(DRAFT, nodes=[dict(CASE, props={"name": "雨滴观察", "purpose": "寻找雨滴"})])
    assert mcp(a, "save_draft", **edited, revision=1)["structuredContent"]["revision"] == 2
    assert mcp(a, "save_draft", **DRAFT, revision=1)["isError"]
    # mcp() starts a fresh service for every call.
    [row] = mcp(a, "list_drafts")["structuredContent"]["drafts"]
    assert row["graph"]["nodes"] == edited["nodes"] and row["revision"] == 2
    assert mcp(a, "get_node", node_id="rain")["isError"]
    assert mcp(a, "search_nodes", query="雨滴观察")["structuredContent"]["nodes"] == []
    assert "rain-music" not in teacher.get("/api/graph").text
    assert all(n["id"] != "rain" for n in teacher.get("/api/graph").json["graph"]["nodes"])


def test_link_22_private_nodes_across_approved_batches_without_sharing(school):
    teacher, reviewer = login(school, "T01"), login(school, "T03")
    token = issue(teacher)
    activities = [{"id": f"ac-bf-{i}", "label": "Activity", "props": {"name": f"观察{i}"}}
                  for i in range(1, 6)]
    resources = [{"id": f"rs-bf-{i}", "label": "Resource", "props": {"name": f"材料{i}"}}
                 for i in range(17)]
    case = dict(CASE, id="cs-butterfly-valley", props={"name": "蝴蝶谷", "purpose": "观察"})
    for key, batch in (("case", [case]), ("activities", activities), ("resources", resources)):
        assert not mcp(token, "save_draft", draft_id=key, nodes=batch, edges=[])["isError"]
        [row] = reviewer.get(PATH).json["drafts"]
        assert reviewer.post(PATH, json=decision(row)).status_code == 200
    assert len(mcp(token, "list_drafts", status="approved")["structuredContent"]["drafts"]) == 3
    edges = [{"id": f"link-{i}", "from": case["id"], "to": n["id"],
              "type": "HAS_ACTIVITY" if i <= 5 else "USES_RESOURCE",
              "props": {"sequence": str(i)} if i <= 5 else {}}
             for i, n in enumerate(activities + resources, 1)]
    assert mcp(token, "get_node", node_id=case["id"])["isError"]
    assert mcp(token, "search_nodes", query="蝴蝶谷")["structuredContent"]["nodes"] == []
    # Start with just the five activities, then replace the pending draft with all 22 links.
    links = dict(draft_id="links", nodes=[], edges=edges[:5])
    assert not mcp(token, "save_draft", **links)["isError"]
    links.update(edges=edges, revision=1)
    assert mcp(token, "validate_draft", **links)["structuredContent"]["valid"]
    assert mcp(token, "save_draft", **links)["structuredContent"]["revision"] == 2
    assert not any(e["from"] == case["id"] for e in teacher.get("/api/graph").json["graph"]["edges"])
    [row] = reviewer.get(PATH).json["drafts"]
    assert row["graph"] == {"nodes": [], "edges": edges}
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    published = teacher.get("/api/graph").json["graph"]["edges"]
    assert all(edge in published for edge in edges)
    assert mcp(token, "get_node", node_id=activities[0]["id"])["isError"]
    assert mcp(token, "related_nodes", node_id=case["id"])["structuredContent"]["edges"] == []
    with kg.connect() as conn:
        share(conn, case["id"], activities[0]["id"])
    [visible] = mcp(token, "related_nodes", node_id=case["id"])["structuredContent"]["edges"]
    assert visible["dst"] == activities[0]["id"]
    # Publishing a new outgoing edge revokes sharing, but later batches can still use the ID.
    extra = dict(EDGE, **{"from": case["id"]})
    assert not mcp(token, "save_draft", draft_id="extra", nodes=[], edges=[extra])["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    assert mcp(token, "get_node", node_id=case["id"])["isError"]
    next_step = dict(edges=[dict(extra, id="next", to="rs-blocks")], nodes=[], draft_id="next")
    assert not mcp(token, "save_draft", **next_step)["isError"]


def test_only_approved_additions_by_same_account_supply_private_endpoints(school):
    token, other = [issue(login(school, name)) for name in ("T01", "T02")]
    reviewer = login(school, "T03")
    link = dict(draft_id="link", nodes=[], edges=[EDGE])
    assert not mcp(token, "save_draft", **dict(DRAFT, edges=[]))["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert mcp(token, "save_draft", **link)["isError"]
    assert reviewer.post(PATH, json=decision(row, "reject")).status_code == 200
    assert mcp(token, "save_draft", **link)["isError"]
    assert not mcp(token, "save_draft", **dict(DRAFT, draft_id="new", edges=[]))["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    assert mcp(other, "save_draft", **link)["isError"]
    assert not mcp(token, "save_draft", **link)["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    # A past edge to a shared resource does not grant a private reference to that resource.
    with kg.connect() as conn:
        conn.execute("UPDATE kg_ai_access SET audience='internal', scope=NULL WHERE id='rs-music'")
    assert mcp(token, "save_draft", **dict(link, draft_id="retry"))["isError"]
    assert mcp(other, "list_drafts")["structuredContent"]["drafts"] == []


def test_link_diagnostics_distinguish_missing_endpoints_direction_and_duplicates(school):
    token = issue(login(school, "T01"))

    def error(nodes, edges):
        response = mcp(token, "save_draft", draft_id="invalid", nodes=nodes, edges=edges)
        assert response["isError"]
        return response["content"][0]["text"]

    # Unknown and unshared IDs must produce the same diagnostic for the same input.
    missing = error([], [EDGE, dict(EDGE, id="more", to="unknown")])
    assert "2 个" in missing and "端点" in missing and "list_drafts" in missing
    assert "rain" in missing and "unknown" in missing
    with kg.connect() as conn:
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('rain','Case','内部内容')")
    assert error([], [EDGE, dict(EDGE, id="more", to="unknown")]) == missing
    activity = {"id": "act", "label": "Activity", "props": {"name": "观察"}}
    theory = {"id": "th", "label": "TheorySupport", "props": {"name": "理论"}}
    invalid = {"id": "bad-link", "type": "SUPPORTED_BY", "from": "act", "to": "th"}
    direction = error([activity, theory], [invalid])
    assert "bad-link" in direction and "方向" in direction and "get_ontology" in direction
    bad_type = error([CASE], [dict(EDGE, type="UNKNOWN")])
    assert "关系类型" in bad_type and "get_ontology" in bad_type
    invalid_step = dict(invalid, type="HAS_ACTIVITY", **{"from": "rain", "to": "act"}, props={"sequence": 1})
    field_error = error([CASE, activity], [invalid_step])
    assert "bad-link" in field_error and "字段" in field_error and "get_ontology" in field_error
    assert "重复" in error([CASE], [EDGE, dict(EDGE, id="another")])
    assert "ID" in error([CASE], [EDGE, EDGE])
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"] == []


def test_mixed_endpoints_and_deleted_endpoint_rechecked_on_approval(school):
    token = issue(login(school, "T01"))
    reviewer = login(school, "T03")
    assert not mcp(token, "save_draft", **dict(DRAFT, edges=[]))["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    activity = {"id": "act", "label": "Activity", "props": {"name": "观察"}}
    step = {"id": "first", "type": "HAS_ACTIVITY", "from": "rain", "to": "act"}
    assert not mcp(token, "save_draft", draft_id="mixed", nodes=[activity], edges=[step, EDGE])["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    with kg.connect() as conn:
        conn.execute("DELETE FROM kg_node WHERE id='rain'")
    result = reviewer.post(PATH, json=decision(row))
    assert result.status_code == 409 and "端点" in result.json["error"]
    assert reviewer.get(PATH).json["drafts"] == [row]
    assert not any(n["id"] == "act" for n in reviewer.get("/api/graph").json["graph"]["nodes"])


def test_approved_link_guidance_explains_why_get_node_may_miss_published_nodes(school):
    token = issue(login(school, "T01"))
    tools = {t["name"]: t["description"] for t in mcp(token)["tools"]}
    assert "nodes=[]" in tools["save_draft"] and "同账号" in tools["save_draft"]
    assert "approved" in tools["list_drafts"] and "共享" in tools["list_drafts"]
    assert "共享" in tools["get_node"]
    guidance = mcp(token, "get_ontology")["structuredContent"]["guidance"]
    assert "list_drafts" in guidance and "approved" in guidance
    for hint in (guidance, tools["list_drafts"], tools["save_draft"]):
        assert "撤销" in hint and "删除" in hint and "validate_draft" in hint


def test_validate_draft_reports_each_bad_edge_without_writes_or_hidden_data(school, caplog):
    caplog.set_level("INFO", logger="kg_mcp")
    user = login(school, "T01")
    token = issue(user)
    before = user.get("/api/graph").json
    tools = {t["name"]: t["annotations"]["readOnlyHint"] for t in mcp(token)["tools"]}
    assert tools["validate_draft"]
    def check(**kwargs):
        reply = mcp(token, "validate_draft", **kwargs)
        assert not reply["isError"], reply["content"]
        return reply["structuredContent"]

    assert check(**DRAFT)["valid"]
    wrong = {**EDGE, "id": "back", "from": "rs-music", "to": "rain"}
    bad = [EDGE, wrong, dict(EDGE, id="dup"), dict(EDGE, id="missing", to="private"),
           dict(EDGE, id="bad", props={"usage": 3})]
    report = check(**dict(DRAFT, edges=bad))
    assert "operation=validate_draft result=invalid" in caplog.text
    assert not report["valid"] and [e["index"] for e in report["issues"]] == [2, 3, 4, 5]
    for item, hint in zip(report["issues"], ["方向", "重复", "端点", "字段"]):
        assert hint in item["message"]
    assert user.get("/api/graph").json == before
    with kg.connect() as conn:
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('private','Resource','不可见')")
    before = user.get("/api/graph").json
    assert check(**dict(DRAFT, edges=bad)) == report
    assert not check(**dict(DRAFT, nodes=[dict(CASE, label="Invalid")]))["valid"]
    malformed = check(**dict(DRAFT, edges=[dict(EDGE, to=None), EDGE, wrong]))
    assert not malformed["valid"] and [e["index"] for e in malformed["issues"]] == [1, 3]
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"] == []
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    assert not check(**DRAFT)["valid"]
    assert check(**DRAFT, revision=1)["valid"]
    assert not check(**DRAFT, revision=2)["valid"]
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"][0]["revision"] == 1
    assert user.get("/api/graph").json == before


def test_progress_resume_by_account_status_and_cursor_without_body(school):
    user = login(school, "T01")
    token = issue(user)
    for key in ("a", "b"):
        assert not mcp(token, "save_draft", **dict(DRAFT, draft_id=key))["isError"]
    def page(key, **args):
        return mcp(key, "list_drafts", summary_only=True, limit=1, **args)["structuredContent"]
    first = page(token)
    [row] = first["drafts"]
    assert "graph" not in row and "观察" not in str(row)
    assert row["nodes"] == [{"id": "rain", "label": "Case"}]
    assert row["edges"] == [EDGE]
    assert first["next_after"] == row["id"]
    assert page(token, after=row["id"])["drafts"][0]["draft_id"] == "b"
    assert page(issue(login(school, "T02")))["drafts"] == []
    assert login(school, "T03").post(PATH, json=decision(row)).status_code == 200
    assert page(token, status="approved")["drafts"][0]["status"] == "approved"
    assert page(token)["drafts"][0]["draft_id"] == "b"
    assert page(token)["next_after"] is None


def test_bad_drafts_and_overwrites_never_enter_queue(school):
    token = issue(login(school, "T01"))
    for invalid in [
        dict(nodes=[], edges=[]), dict(nodes=[dict(CASE, id="cs-nap")], edges=[]),
        dict(nodes=[dict(CASE, props={"name": "n", "teacher": "private"})]),
        dict(nodes=[dict(CASE, props={"name": "n", "theme_network": [1]})]),
        dict(nodes=[CASE, CASE]), dict(edges=[dict(EDGE, to="missing")]),
        dict(edges=[dict(EDGE, type="HAS_ACTIVITY")]), dict(edges=[dict(EDGE, **{"from": "cs-nap"})]),
        dict(edges=[dict(EDGE, id="bad id")]), dict(nodes=[dict(CASE, label="Fake")])
    ]:
        assert mcp(token, "save_draft", **{**DRAFT, **invalid})["isError"], invalid
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"] == []


def decision(row, action="approve"):
    return {"id": row["id"], "revision": row["revision"], "action": action}


def test_review_permissions_stale_and_atomic_publication(school, monkeypatch):
    teacher, other, reviewer, owner = [login(school, name) for name in ("T01", "T02", "T03", "OWNER")]
    token = issue(teacher)
    mcp(token, "save_draft", **DRAFT)
    assert school.test_client().get(PATH).status_code == 401
    assert teacher.get(PATH, headers={"X-KG-Account": "T03"}).status_code == 401
    assert teacher.get(PATH, headers={"X-KG-Account": ""}).status_code in (401, 403)
    assert other.get(PATH).json["drafts"] == []
    [row] = reviewer.get(PATH).json["drafts"]
    assert teacher.get(PATH).json["drafts"] == [row]
    assert row["author"] == "T01" and row["graph"]["edges"] == [EDGE]
    assert teacher.post(PATH, json=decision(row)).status_code == 403
    assert owner.post(PATH, json=decision(row), headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert owner.post(PATH, json={**decision(row), "action": "unknown"}).status_code == 400
    assert not mcp(token, "save_draft", **DRAFT, revision=1)["isError"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 409
    before = owner.get("/api/graph").json
    [latest] = owner.get(PATH).json["drafts"]
    with monkeypatch.context() as changes:
        def fail(cur, graph):
            cur.execute("INSERT INTO kg_node (id,label,name) VALUES ('rain','Case','partial')")
            raise psycopg.OperationalError("private")
        changes.setattr(kg, "upsert_graph", fail)
        assert reviewer.post(PATH, json=decision(latest)).status_code == 503
    assert owner.get("/api/graph").json == before
    assert reviewer.post(PATH, json=decision(latest)).status_code == 200
    assert owner.post(PATH, json=decision(latest, "reject")).status_code == 409
    assert not reviewer.get(PATH).json["drafts"]
    assert owner.put("/api/graph", json=before).status_code == 409
    assert mcp(token, "save_draft", **DRAFT, revision=2)["isError"]
    assert mcp(token, "get_node", node_id="rain")["isError"]
    with kg.connect() as conn:
        share(conn, "rain")
    assert mcp(token, "get_node", node_id="rain")["structuredContent"]["name"] == "雨滴观察"
    assert mcp(token, "related_nodes", node_id="rain")["structuredContent"]["edges"][0]["dst"] == "rs-music"
    assert mcp(token, "list_drafts", status="approved")["structuredContent"]["drafts"][0]["revision"] == 2
    with kg.connect() as conn:
        assert conn.execute("SELECT reviewer FROM kg_mcp_draft").fetchone() == ("T03",)


def test_owner_can_confirm_existing_drafts_without_other_reviewers(school, monkeypatch):
    token = issue(login(school, "OWNER"))
    for key in ("first", "second"):
        assert not mcp(token, "save_draft", **dict(DRAFT, draft_id=key))["isError"]
    monkeypatch.delenv("KG_REVIEWERS")
    owner = login(webapp.create_app(), "OWNER")
    first, second = owner.get(PATH).json["drafts"]
    before = owner.get("/api/graph").json
    for row, action in [(first, "approve"), (second, "reject")]:
        body = decision(row, action)
        assert owner.post(PATH, json=body).status_code == 403
        for invalid in (False, 1, "true"):
            assert owner.post(PATH, json=dict(body, confirm_self_review=invalid)).status_code == 403
    reject = dict(decision(second, "reject"), confirm_self_review=True)
    assert owner.post(PATH, json=reject).json == {"status": "rejected"}
    assert owner.get("/api/graph").json == before
    approve = dict(decision(first), confirm_self_review=True)
    assert not mcp(token, "save_draft", **dict(DRAFT, draft_id="first"), revision=1)["isError"]
    assert owner.post(PATH, json=approve).status_code == 409
    [current] = owner.get(PATH).json["drafts"]
    assert owner.post(PATH, json=decision(current)).status_code == 403
    approve = dict(decision(current), confirm_self_review=True)
    assert owner.post(PATH, json=approve).json == {"status": "approved"}
    assert owner.post(PATH, json=approve).status_code == 409
    graph = owner.get("/api/graph").json["graph"]
    assert dict(CASE, subtype=None) in graph["nodes"]
    assert dict(EDGE, props={}) in graph["edges"]
    assert mcp(token, "get_node", node_id="rain")["isError"]
    with kg.connect() as conn:
        assert conn.execute("""
            SELECT author, reviewer, status, decided_at IS NOT NULL FROM kg_mcp_draft ORDER BY id
        """).fetchall() == [("OWNER", "OWNER", "approved", True), ("OWNER", "OWNER", "rejected", True)]


def test_self_review_confirmation_cannot_elevate_teacher_or_reviewer(school):
    for account in ("T01", "T03"):
        user = login(school, account)
        assert not mcp(issue(user), "save_draft", **DRAFT)["isError"]
        row = next(d for d in user.get(PATH).json["drafts"] if d["author"] == account)
        for action in ("approve", "reject"):
            body = dict(decision(row, action), confirm_self_review=True, author="OWNER")
            assert user.post(PATH, json=body).status_code == 403


def test_duplicate_race_rejection_and_no_unconfirmed_owner_self_review(school):
    owner, reviewer = login(school, "OWNER"), login(school, "T03")
    token = issue(owner)
    for key in ("first", "second"):
        assert not mcp(token, "save_draft", **dict(DRAFT, draft_id=key))["isError"]
    a, b = owner.get(PATH).json["drafts"]
    assert owner.post(PATH, json=decision(a)).status_code == 403
    assert reviewer.post(PATH, json=decision(a)).status_code == 200
    assert reviewer.post(PATH, json=decision(b)).status_code == 409
    assert reviewer.post(PATH, json=decision(b, "reject")).status_code == 200
    assert mcp(token, "list_drafts", status="rejected")["structuredContent"]["drafts"][0]["draft_id"] == "second"


def test_disabled_by_default_and_demo_self_review_isolated(school, monkeypatch):
    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("needs demo database")
    assert demo != kg.DSN
    with monkeypatch.context() as changes:
        changes.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
        with kg.connect() as conn:
            conn.execute((ROOT / "db/mcp_tokens.sql").read_text())
            conn.execute((ROOT / "db/mcp_drafts.sql").read_text())
            conn.execute("TRUNCATE kg_mcp_draft, kg_mcp_token, kg_node CASCADE")
            share_sample(conn, "demo")
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    monkeypatch.setenv("KG_MCP_DSN", demo)
    disabled = login(webapp.create_app(), "DEMO")
    assert disabled.get(PATH).status_code == 404
    assert b"data-reviews" not in disabled.get("/").data.split(b"<body", 1)[1].split(b">", 1)[0]
    token = issue(disabled)
    assert len(mcp(token)["tools"]) == 3
    monkeypatch.setenv("KG_MCP_DRAFTS", "demo")
    demo_app = webapp.create_app()
    assert login(demo_app, "T03").get(PATH).status_code == 404
    client = login(demo_app, "DEMO")
    assert b'data-reviews="true"' in client.get("/").data
    assert not mcp(token, "save_draft", **dict(DRAFT, edges=[]))["isError"]
    [row] = client.get(PATH).json["drafts"]
    assert client.post(PATH, json=decision(row)).status_code == 200
    assert mcp(token, "get_node", node_id="rain")["isError"]
    with psycopg.connect(demo) as conn:
        share(conn, "rain")
    assert mcp(token, "get_node", node_id="rain")["structuredContent"]["name"] == "雨滴观察"
    assert "雨滴观察" not in str(login(school, "OWNER").get("/api/graph").json)


def test_parallel_submissions_keep_identity_and_only_one_reviewer_can_publish(school):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    tokens = [issue(login(school, name)) for name in ("T01", "T02")]

    async def parallel():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000"
        ) as http:
            results = await asyncio.gather(*[
                invoke(http, token, "save_draft", **dict(DRAFT, nodes=[dict(CASE, props={
                    "name": f"观察雨滴{i}", "purpose": "听雨"})])) for i, token in enumerate(tokens)])
            assert not any(reply["isError"] for reply in results)
            own = await asyncio.gather(*[invoke(http, token, "list_drafts") for token in tokens])
            for i, reply in enumerate(own):
                [row] = reply["structuredContent"]["drafts"]
                assert row["graph"]["nodes"][0]["props"]["name"] == f"观察雨滴{i}"

    asyncio.run(parallel())
    users = [login(school, name) for name in ("OWNER", "T03")]
    row = users[0].get(PATH).json["drafts"][0]
    barrier = Barrier(2)

    def approve(user):
        barrier.wait(timeout=5)
        return user.post(PATH, json=decision(row)).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, users)) == [200, 409]
    with kg.connect() as conn:
        assert conn.execute("SELECT count(*) FROM kg_mcp_draft WHERE status='approved'").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM kg_node WHERE id='rain'").fetchone() == (1,)


def test_add_activity_to_existing_case_and_require_complete_props_at_approval(school):
    teacher = login(school, "T01")
    token = issue(teacher)
    reviewer = login(school, "T03")
    activity = {"id":"walk", "label":"Activity", "props":{"name":"散步"}}
    edge = {"id":"step1", "type":"HAS_ACTIVITY", "from":"cs-nap", "to":"walk", "props":{"sequence":"1"}}
    assert not mcp(token, "save_draft", draft_id="activity", nodes=[activity], edges=[edge])["isError"]
    assert not mcp(token, "save_draft", draft_id="unfinished",
                   nodes=[dict(CASE, props={"name": "雨"})], edges=[])["isError"]
    first, second = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(first)).status_code == 200
    assert reviewer.post(PATH, json=decision(second)).status_code == 409
    assert teacher.get(PATH).json["drafts"] == [second]
    assert edge in reviewer.get("/api/graph").json["graph"]["edges"]


def test_live_search_indexes_only_approved_mcp_content(school, monkeypatch):
    import search_service
    from test_embed import StubModel

    monkeypatch.setenv("KG_SEARCH", "live")
    teacher = login(school, "T01")
    reviewer = login(school, "T03")
    page = teacher.get("/").data
    assert b'data-search="true" data-mcp="true" data-reviews="true"' in page
    assert set(search_service.databases()) == {"live"}
    model = StubModel()
    search_service.index_pending(model)
    model.calls.clear()
    mcp(issue(teacher), "save_draft", **DRAFT)
    search_service.index_pending(model)
    assert model.calls == []
    [draft] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(draft)).status_code == 200
    search_service.index_pending(model)
    assert len(model.calls) == 1 and CASE["props"]["name"] in model.calls[0][0]
    with kg.connect() as conn:
        assert conn.execute("SELECT embedding IS NOT NULL FROM kg_node WHERE id = %s",
                            (CASE["id"],)).fetchone() == (True,)


def test_direct_drafts_bound_to_authenticated_author_match_mcp(school):
    from knowledge import KnowledgeService

    token = issue(login(school, "T01"))
    author = KnowledgeService(kg.DSN, draft_author="T01")
    other = KnowledgeService(kg.DSN, draft_author="T02")
    saved = asyncio.run(author.save_draft(**DRAFT))
    assert saved == {"draft_id": "rain-plan", "status": "pending", "revision": 1}
    assert asyncio.run(author.list_drafts()) == mcp(token, "list_drafts")["structuredContent"]
    assert asyncio.run(other.list_drafts()) == {"drafts": []}
    with pytest.raises(ValueError, match="已更新"):
        asyncio.run(other.save_draft(**DRAFT, revision=1))
    assert mcp(token, "save_draft", **DRAFT, revision=1)["structuredContent"]["revision"] == 2
    with pytest.raises(ValueError, match="已更新"):
        asyncio.run(author.save_draft(**DRAFT, revision=1))
    assert asyncio.run(author.search_nodes("雨滴观察")) == {"nodes": []}


def test_direct_drafts_require_identity_and_bounded_inputs(monkeypatch):
    from knowledge import KnowledgeService

    def unexpected(*args, **kwargs):
        pytest.fail("unauthorized or invalid draft request reached the database")

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", unexpected)
    reader = KnowledgeService("dbname=unused")
    with pytest.raises(PermissionError):
        asyncio.run(reader.save_draft(**DRAFT))
    with pytest.raises(PermissionError):
        asyncio.run(reader.list_drafts())
    author = KnowledgeService("dbname=unused", draft_author="T01")
    for args in (dict(limit=21), dict(status="any"), dict(after=-1)):
        with pytest.raises(ValueError):
            asyncio.run(author.list_drafts(**args))
    for args in (dict(revision=-1), dict(draft_id="bad id"), dict(author="T02")):
        with pytest.raises(ValueError):
            asyncio.run(author.save_draft(**{**DRAFT, **args}))


def test_agent_search_is_scoped_and_sees_only_published_drafts(school, monkeypatch):
    with kg.connect() as conn:
        conn.execute((ROOT / "db/ai_search.sql").read_text())
        conn.execute("TRUNCATE kg_ai_scope, kg_ai_vector, kg_ai_withheld")
        conn.execute("INSERT INTO kg_ai_scope(scope) VALUES ('live')")
    token = issue(login(school, "T01"))
    reviewer = login(school, "T03")
    monkeypatch.delenv("KG_AI_SEARCH", raising=False)
    assert "search_knowledge" not in {t["name"] for t in mcp(token)["tools"]}
    assert "get_teaching_context" not in {t["name"] for t in mcp(token)["tools"]}
    monkeypatch.setenv("KG_AI_SEARCH", "demo")
    with pytest.raises(ValueError, match="KG_AI_SEARCH"):
        kg_mcp.create_app()
    monkeypatch.setenv("KG_AI_SEARCH", "live")
    monkeypatch.setenv("KG_ENCODER_SOCKET", "/unavailable.sock")
    tools = {t["name"]: t for t in mcp(token)["tools"]}
    assert tools["get_teaching_context"]["annotations"]["readOnlyHint"]
    assert set(tools["get_teaching_context"]["inputSchema"]["properties"]) == {
        "topic", "age_group", "prefer_community_resources", "limit"}
    assert tools["search_knowledge"]["annotations"]["readOnlyHint"]
    assert set(tools["search_knowledge"]["inputSchema"]["properties"]) == {"query", "label", "limit"}
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    assert mcp(token, "search_knowledge", query="雨滴观察")["structuredContent"]["nodes"] == []
    assert mcp(token, "get_teaching_context", topic="雨滴观察")["structuredContent"]["cases"] == []
    [draft] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(draft)).status_code == 200
    assert mcp(token, "get_node", node_id="rain")["isError"]
    with kg.connect() as conn:
        share(conn, "rain")
    result = mcp(token, "search_knowledge", query="雨滴观察")["structuredContent"]
    assert result["mode"] == "keyword" and result["nodes"][0]["id"] == "rain"
    evidence = mcp(token, "get_teaching_context", topic="雨滴观察")["structuredContent"]
    assert evidence["cases"][0]["id"] == "rain" and evidence["resources"][0]["id"] == "rs-music"
    with kg.connect() as conn:
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('rain')")
    assert mcp(token, "search_knowledge", query="雨滴观察")["structuredContent"]["nodes"] == []
    assert mcp(token, "get_teaching_context", topic="雨滴观察")["structuredContent"]["cases"] == []


def test_ai_rules_apply_to_draft_references_and_when_search_is_off(school, monkeypatch):
    with kg.connect() as conn:
        conn.execute((ROOT / "db/ai_search.sql").read_text())
        conn.execute("TRUNCATE kg_ai_scope, kg_ai_withheld")
        conn.execute("INSERT INTO kg_ai_scope(scope) VALUES ('live')")
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('rs-music')")
    monkeypatch.delenv("KG_AI_SEARCH", raising=False)
    token = issue(login(school, "T01"))
    assert mcp(token, "get_node", node_id="rs-music")["isError"]
    assert mcp(token, "save_draft", **DRAFT)["isError"]
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"] == []


def test_batch_diagnostics_identify_safe_fields_and_version_conflict(school):
    token = issue(login(school, "T01"))

    def preview(**args):
        return mcp(token, "validate_draft", **dict(DRAFT, **args))["structuredContent"]

    activity = {"id": "ac", "label": "Activity", "props": {"name": "观察", "content": ["不应回显"]}}
    result = preview(nodes=[CASE, activity])
    assert result["draft_id"] == DRAFT["draft_id"] and not result["valid"]
    problem = result["issues"][0]
    assert problem["code"] == "invalid" and "节点 2" in problem["message"]
    assert "props.content" in problem["message"] and "不应回显" not in str(result)
    bad = dict(EDGE, props={"usage": 3})
    [problem] = preview(edges=[bad])["issues"]
    assert problem["index"] == 1 and "props.usage" in problem["message"]
    assert problem["code"] == "invalid"
    # Compact HTTP fits, but the application's spaced graph serialization exceeds the limit.
    tags = dict(CASE, label="Resource", props={"name": "材料", "tags": ["a"] * 3400})
    assert preview(nodes=[tags])["issues"][0]["code"] == "oversize"
    assert preview(nodes=[dict(CASE, props={"name": "a\0b"})])["issues"][0]["code"] == "invalid"
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    assert preview()["issues"][0]["code"] == "conflict"
    assert "16384" in mcp(token, "get_ontology")["structuredContent"]["guidance"]


def test_find_shared_case_by_id_and_prevent_duplicate_case_in_resource_draft(school, monkeypatch):
    monkeypatch.setenv("KG_AI_SEARCH", "live")
    user = issue(login(school, "T02"))
    with kg.connect() as db:
        db.execute("INSERT INTO kg_node(id,label,name) VALUES ('case-dye','Case','大班主题活动《有趣的扎染》')")
        share(db, "case-dye")
    for search in ("search_nodes", "search_knowledge"):
        rows = mcp(user, search, query="case-dye", label="Case")["structuredContent"]["nodes"]
        assert rows[0]["id"] == "case-dye"
        assert not mcp(user, search, query="case-dye", label="Activity")["structuredContent"]["nodes"]
    duplicate = dict(CASE, id="new", props={"name":" 有趣的 扎染 ", "purpose":"观察"})
    args = dict(draft_id="supplement", nodes=[duplicate], edges=[])
    result = mcp(user, "validate_draft", **args)["structuredContent"]
    assert not result["valid"] and result["issues"][0]["code"] == "duplicate_case"
    assert "case-dye" in result["issues"][0]["message"]
    assert mcp(user, "save_draft", **args)["isError"]
    assert not mcp(user, "list_drafts")["structuredContent"]["drafts"]
    same = [dict(CASE, id="one"), dict(CASE, id="two")]
    assert mcp(user, "save_draft", **dict(args, nodes=same))["isError"]


def test_unshared_case_not_disclosed_and_approval_rechecks_duplicate(school):
    owner = login(school, "OWNER")
    token = issue(login(school, "T01"))
    before = mcp(token, "validate_draft", **DRAFT)["structuredContent"]
    assert before["valid"]
    with kg.connect() as db:
        db.execute("INSERT INTO kg_node(id,label,name) VALUES ('hidden-id','Case','雨滴观察')")
    assert mcp(token, "validate_draft", **DRAFT)["structuredContent"] == before
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    [row] = owner.get(PATH).json["drafts"]
    blocked = owner.post(PATH, json=decision(row))
    assert blocked.status_code == 409 and "同名" in blocked.json["error"]
    assert len(owner.get(PATH).json["drafts"]) == 1
    assert not any(n["id"] == "rain" for n in owner.get("/api/graph").json["graph"]["nodes"])


def test_two_approvers_cannot_publish_duplicate_cases(school):
    from concurrent.futures import ThreadPoolExecutor

    for name in ("T01", "T02"):
        token = issue(login(school, name))
        assert not mcp(token, "save_draft", draft_id=name,
                       nodes=[dict(CASE, id="rain-" + name)], edges=[])["isError"]
    clients = [login(school, name) for name in ("OWNER", "T03")]
    drafts = clients[0].get(PATH).json["drafts"]
    assert len(drafts) == 2
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(client.post, PATH, json=decision(draft)) for client, draft in zip(clients, drafts)]
        assert sorted(job.result().status_code for job in results) == [200, 409]
    assert len(clients[0].get(PATH).json["drafts"]) == 1


def test_development_philosophies_are_reusable_and_private_after_review(school):
    teacher, reviewer = login(school, "T01"), login(school, "T03")
    token = issue(teacher)
    schema = mcp(token, "get_ontology", label="Philosophy")["structuredContent"]
    examples = [
        ("ph-need", "DevelopmentNeed", "交往与参与", "需要交换发现的机会"),
        ("ph-goal", "DevelopmentGoal", "中班·同伴合作", "能分工观察"),
        ("ph-compare", "KeyExperience", "对照观察记录", "比较记录并修正判断"),
    ]
    nodes = [{"id": nid, "label": "Philosophy", "subtype": key, "props": {"name": name, "statement": text}}
             for nid, key, name, text in examples]
    expected = {n["id"]: n["subtype"] for n in nodes}
    assert set(expected.values()) <= schema["labels"]["Philosophy"]["subtypes"].keys()
    case = dict(CASE, id="flowers", props={"name": "中班·花与昆虫", "purpose": "观察昆虫"})
    edges = [{"id": "link-" + nid, "type": "ALIGNS_WITH", "from": "flowers", "to": nid} for nid in expected]
    edges.append({"id": "reuse", "type": "ALIGNS_WITH", "from": CASE["id"], "to": "ph-compare"})
    draft = dict(draft_id="flowers", nodes=[case, CASE, *nodes], edges=edges)
    bad = dict(draft, nodes=[dict(nodes[0], subtype="Unknown")], edges=[])
    assert not mcp(token, "validate_draft", **bad)["structuredContent"]["valid"]
    assert mcp(token, "save_draft", **bad)["isError"]
    assert mcp(token, "validate_draft", **draft)["structuredContent"]["valid"]
    assert not mcp(token, "save_draft", **draft)["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row)).status_code == 200
    data = teacher.get("/api/graph").json
    assert teacher.put("/api/graph", json=data).status_code == 200
    graph = teacher.get("/api/graph").json["graph"]
    assert {n["id"]: n["subtype"] for n in graph["nodes"] if n["id"] in expected} == expected
    assert all(dict(e, props={}) in graph["edges"] for e in edges)
    for nid in expected:
        assert mcp(token, "get_node", node_id=nid)["isError"]
    with kg.connect() as conn:
        share(conn, *expected)
    for nid, key in expected.items():
        assert mcp(token, "get_node", node_id=nid)["structuredContent"]["subtype"] == key

def test_approved_link_cannot_use_deleted_or_retyped_private_id(school):
    reviewer = login(school, "T03")
    token = issue(login(school, "T01"))
    assert not mcp(token, "save_draft", **dict(DRAFT, edges=[]))["isError"]
    [draft] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(draft)).status_code == 200
    link = dict(draft_id="missing", nodes=[], edges=[EDGE])
    with kg.connect() as conn:
        conn.execute("DELETE FROM kg_node WHERE id='rain'")
    result = mcp(token, "save_draft", **link)
    assert result["isError"] and "端点" in result["content"][0]["text"]
    with kg.connect() as conn:
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('rain','Activity','内部资料')")
    report = mcp(token, "validate_draft", **link)["structuredContent"]
    assert not report["valid"] and "内部资料" not in str(report)
    assert mcp(token, "save_draft", **link)["content"] == result["content"]
    assert mcp(token, "list_drafts")["structuredContent"]["drafts"] == []


def test_pending_page_marks_all_missing_external_ids_and_refreshes(school):
    owner = login(school, "OWNER")
    teacher = login(school, "T01")
    other = login(school, "T02")
    graph = dict(nodes=[dict(CASE, id="local")], edges=[
        {"id":f"part-{i}", "from":"local", "to":f"old-{i}", "type":"PART_OF"} for i in range(9)
    ] + [{"id":"two", "from":"old-0", "to":"old-1", "type":"RELATED_TO"}])
    from psycopg.types.json import Jsonb
    with kg.connect() as conn:
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO kg_mcp_draft(author,draft_id,graph) VALUES ('T01',%s,%s)",
                            [(f"batch-{i}", Jsonb(graph)) for i in range(14)])
    page = owner.get(PATH).json
    assert len(page["drafts"]) == 10 and page["more"]
    expected = [f"old-{i}" for i in range(9)]
    assert page["missing_endpoints"] == {str(row["id"]):expected for row in page["drafts"]}
    assert teacher.get(PATH).json["missing_endpoints"] == page["missing_endpoints"]
    assert other.get(PATH).json["missing_endpoints"] == {}
    after = page["drafts"][-1]["id"]
    assert len(owner.get(PATH, query_string={"after":after}).json["missing_endpoints"]) == 4
    result = owner.post(PATH, json=decision(page["drafts"][0]))
    assert result.status_code == 409 and "9 个关系端点" in result.json["error"]
    with kg.connect() as conn:
        conn.execute("""INSERT INTO kg_node(id,label,name)
                        SELECT 'old-'||i,'Case','内部资料' FROM generate_series(0,8) i""")
    assert owner.get(PATH).json["missing_endpoints"] == {}
    assert owner.get(PATH).json["drafts"] == page["drafts"]
