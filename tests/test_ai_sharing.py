"""Builder sharing on disposable databases, through the real review and MCP paths."""
import hashlib
import os
import secrets

import psycopg
import pytest

import webapp
from conftest import ROOT, kg, share_sample
from test_reviews import DRAFT, PATH, decision, issue, login, mcp, school

API = "/api/ai-sharing"


@pytest.fixture
def app(school, monkeypatch):
    with psycopg.connect(kg.DSN) as conn:
        conn.execute((ROOT / "db/ai_sharing.sql").read_text())
    monkeypatch.setenv("KG_AI_SHARING", "live")
    return webapp.create_app()


def rows(client):
    response = client.get(API)
    assert response.status_code == 200
    return {n["id"]: n for n in response.json["nodes"]}


def test_publication_is_internal_and_explained_to_teacher(app):
    teacher, reviewer = login(app, "T01"), login(app, "T03")
    token = issue(teacher)
    assert not mcp(token, "save_draft", **DRAFT)["isError"]
    assert "rain" not in rows(teacher)
    [pending] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(pending)).status_code == 200
    assert mcp(token, "get_node", node_id="rain")["isError"]
    rain = rows(teacher)["rain"]
    assert rain["status"] == "internal" and rain["fields"] == {"purpose": "体验自然"}
    assert rain["links"] == [["USES_RESOURCE", "rs-music"]]
    assert teacher.get(API).json["manage"] is False
    assert 'data-sharing="true"' in teacher.get("/").text


def batch(nodes, audience="agent", **extra):
    return {"audience": audience, **extra,
            "nodes": [{"id": n["id"], "revision": n["revision"]} for n in nodes]}


def test_batch_restores_search_then_edit_and_revoke_hide_current_version(app, monkeypatch):
    import search_service
    from test_embed import StubModel

    monkeypatch.setenv("KG_AI_SEARCH", "live")
    monkeypatch.delenv("KG_ENCODER_SOCKET", raising=False)
    owner = login(app, "OWNER")
    token = issue(owner)
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('dye','Case','有趣的扎染')")
        for i in range(25):
            label, rel = ("Activity", "HAS_ACTIVITY") if i < 10 else ("Resource", "USES_RESOURCE")
            conn.execute("INSERT INTO kg_node(id,label,name) VALUES (%s,%s,%s)", (f"d{i}", label, f"示例{i}"))
            conn.execute("INSERT INTO kg_edge(id,src,dst,type) VALUES (%s,'dye',%s,%s)", (f"dye-e{i}", f"d{i}", rel))
    graph = owner.get("/api/graph").json
    assert mcp(token, "search_nodes", query="扎染")["structuredContent"]["nodes"] == []
    assert mcp(token, "search_knowledge", query="扎染")["structuredContent"]["nodes"] == []
    assert mcp(token, "get_teaching_context", topic="扎染")["structuredContent"]["cases"] == []
    selected = [r for k, r in rows(owner).items() if k.startswith("d") and r["status"] == "internal"]
    assert len(selected) == 26
    assert owner.post(API, json=batch(selected)).json == {"changed": 26}
    assert owner.get("/api/graph").json == graph
    assert rows(owner)["dye"]["status"] == "keyword"
    assert mcp(token, "search_nodes", query="扎染")["structuredContent"]["nodes"][0]["id"] == "dye"
    with psycopg.connect(kg.DSN) as conn:
        search_service.index_agent_documents(conn, "live", StubModel())
    assert mcp(token, "search_knowledge", query="扎染")["structuredContent"]["nodes"][0]["id"] == "dye"
    assert mcp(token, "get_teaching_context", topic="扎染")["structuredContent"]["cases"][0]["id"] == "dye"
    assert len(mcp(token, "related_nodes", node_id="dye", relation="HAS_ACTIVITY")["structuredContent"]["edges"]) == 10
    visible = rows(owner)
    assert visible["dye"]["status"] == "ready"
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("UPDATE kg_node SET name='新版本' WHERE id='d0'")
    assert rows(owner)["d0"]["status"] == "internal"
    assert owner.post(API, json=batch([visible["dye"]], "internal")).json == {"changed": 1}
    assert mcp(token, "get_node", node_id="dye")["isError"]
    assert mcp(token, "get_teaching_context", topic="扎染")["structuredContent"]["cases"] == []
    assert mcp(token, "related_nodes", node_id="dye")["structuredContent"]["edges"] == []
    assert rows(owner)["d1"]["status"] == "ready"


def test_stale_or_blocked_selection_rolls_back_and_checks_scope(app, school):
    assert login(school, "OWNER").get(API).status_code == 404
    owner = login(app, "OWNER")
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("""INSERT INTO kg_node(id,label,name) VALUES
                     ('a','Case','图案'),('b','Resource','白布'),('c','Resource','联系电话')""")
    current = rows(owner)
    a, b, c = [current[k] for k in "abc"]
    assert c["status"] == "restricted" and c["fields"] is None
    for name in ("T01", "T03"):
        assert login(app, name).post(API, json=batch([a])).status_code == 403
    assert owner.post(API, json=batch([a]), headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert owner.post(API, json=batch([a], "public")).status_code == 400
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('b')")
    assert rows(owner)["b"]["status"] == "withheld"
    for invalid in (b, c, a):
        assert owner.post(API, json=batch([a, invalid])).status_code == 409
        assert rows(owner)["a"] == a
    assert owner.post(API, json=batch([a])).status_code == 200
    assert owner.post(API, json=batch([rows(owner)["a"]], "internal")).status_code == 200
    assert owner.post(API, json=batch([a])).status_code == 409
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("UPDATE kg_ai_scope SET scope='demo'")
    assert owner.get(API).status_code == 503
    assert owner.post(API, json=batch([a])).status_code == 409


def test_shared_demo_login_needs_independent_management_key(school, monkeypatch):
    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("needs demo database")
    assert demo != kg.DSN
    with monkeypatch.context() as changes:
        changes.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
        with kg.connect() as conn:
            conn.execute("TRUNCATE kg_node CASCADE")
            share_sample(conn, "demo")
            conn.execute((ROOT / "db/ai_sharing.sql").read_text())
            conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('cloth','Resource','白布')")
    monkeypatch.setenv("KG_AI_SHARING", "demo")
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    monkeypatch.delenv("KG_AI_DEMO_KEY_SHA256", raising=False)
    client = login(webapp.create_app(), "DEMO")
    assert client.get(API).json["manage"] is False
    node = rows(client)["cloth"]
    key = secrets.token_urlsafe(32)
    assert client.post(API, json=batch([node], key=key)).status_code == 403
    digest = hashlib.sha256(key.encode()).hexdigest()
    monkeypatch.setenv("KG_AI_DEMO_KEY_SHA256", digest)
    enabled = webapp.create_app()
    assert login(enabled, "OWNER").get(API).status_code == 404
    client = login(enabled, "DEMO")
    assert client.get(API).json["manage"] is True
    assert digest not in client.get(API).text
    for wrong in (None, "DEMO-test", digest, key + "x"):
        assert client.post(API, json=batch([node], key=wrong)).status_code == 403
    assert client.post(API, json=batch([node], key=key)).json == {"changed": 1}
    revoke = batch([rows(client)["cloth"]], "internal")
    assert client.post(API, json=revoke).status_code == 403
    assert client.post(API, json=dict(revoke, key=key)).status_code == 200


def test_web_role_can_only_use_scoped_view_and_function(app):
    # Exercise the actual GRANTs without leaving any roles or changes behind.
    with psycopg.connect(kg.DSN) as conn, conn.transaction(force_rollback=True):
        if not conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs disposable cluster administrator for SET ROLE")
        conn.execute("CREATE ROLE kg_sharing_test NOLOGIN")
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('dye','Case','扎染')")
        assert conn.execute("""SELECT
            has_table_privilege('kg_sharing_test', 'kg_ai_status', 'SELECT'),
            has_function_privilege('kg_sharing_test','kg_ai_share(text,text,jsonb)','EXECUTE')
        """).fetchone() == (False, False)
        conn.execute("GRANT SELECT ON kg_ai_binding, kg_ai_status TO kg_sharing_test")
        conn.execute("GRANT EXECUTE ON FUNCTION kg_ai_share(text,text,jsonb) TO kg_sharing_test")
        conn.execute("SET LOCAL ROLE kg_sharing_test")
        assert conn.execute("""SELECT has_table_privilege(current_user,'kg_ai_access','UPDATE'),
                                has_table_privilege(current_user,'kg_ai_candidate','SELECT')
                            """).fetchone() == (False, False)
        assert conn.execute("""
            SELECT kg_ai_share('live','agent',jsonb_agg(jsonb_build_object('id',id,'revision',revision)))
            FROM kg_ai_status WHERE id='dye'
        """).fetchone() == (1,)
        assert conn.execute("SELECT status FROM kg_ai_status WHERE id='dye'").fetchone() == ('keyword',)
