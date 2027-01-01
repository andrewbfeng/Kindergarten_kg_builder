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


def test_revoke_is_atomic_without_rescanning_teaching_content(app):
    with psycopg.connect(kg.DSN) as conn, conn.transaction(force_rollback=True):
        conn.execute("""INSERT INTO kg_node(id,label,name) VALUES
                        ('a','Case','图案'),('b','Resource','白布')""")
        chosen = conn.execute("""
            UPDATE kg_ai_access SET scope='live', audience='agent', teaching_reviewed=true,
                role_name='志愿者', reviewed_revision=revision, privacy_hint='clear'
            WHERE id IN ('a','b') RETURNING id,revision::text
        """).fetchall()
        a, b = [dict(id=k, revision=v) for k, v in chosen]

        def revoke(scope, items):
            return conn.execute("SELECT kg_ai_share(%s,'internal',%s)",
                                (scope, psycopg.types.json.Jsonb(items))).fetchone()[0]

        for scope, items in [('demo', [a]), ('live', [a, a]), ('live', [a, dict(b, revision='old')])]:
            with pytest.raises(psycopg.Error) as error, conn.transaction():
                revoke(scope, items)
            assert error.value.sqlstate == 'P0058'
        # A withdrawal must not depend on the expensive content checks for new grants.
        conn.execute("""
            CREATE OR REPLACE FUNCTION kg_ai_risk(value text, teaching boolean)
            RETURNS text LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'unexpected content scan'; END $$
        """)
        assert revoke('live', [a, b]) == 2
        assert conn.execute("""
            SELECT count(*) FROM kg_ai_access WHERE id IN ('a','b')
              AND audience='internal' AND scope IS NULL AND NOT teaching_reviewed
              AND role_name IS NULL AND reviewed_revision IS NULL AND privacy_hint IS NULL
              AND revision::text NOT IN (%s,%s)
        """, (a["revision"], b["revision"])).fetchone() == (2,)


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
        assert client.post(API, json={"check": "health", "key": wrong}).status_code == 403
        assert client.post(API, json=batch([node], key=wrong)).status_code == 403
    report = client.post(API, json={"check": "health", "key": key})
    assert report.json["counts"]["published"] == 1 and key not in report.text
    assert client.post(API, json=batch([node], key=key)).json == {"changed": 1}
    revoke = batch([rows(client)["cloth"]], "internal")
    assert client.post(API, json=revoke).status_code == 403
    assert client.post(API, json=dict(revoke, key=key)).status_code == 200
    with psycopg.connect(demo) as db:
        db.execute((ROOT / "db/ai_relationships.sql").read_text())
    try:
        with psycopg.connect(demo) as db:
            db.execute("INSERT INTO kg_node(id,label,name) VALUES ('art','Case','创作')")
            db.execute("INSERT INTO kg_edge(id,type,src,dst) VALUES ('use','USES_RESOURCE','art','cloth')")
        assert client.post(API, json=batch(list(rows(client).values()), key=key)).json == {"changed": 2}
        [edge] = client.get(API).json["edges"]
        grant = {"audience": "agent", "edges": [{"id": "use", "revision": edge["revision"]}]}
        assert client.post(API, json=grant).status_code == 403
        assert client.post(API, json=dict(grant, key=key)).json == {"changed": 1}
        with psycopg.connect(demo) as db:
            db.execute("INSERT INTO kg_node(id,label,subtype,name) VALUES ('rs-guide','Resource','Human','讲解')")
        node = rows(client)["rs-guide"]
        selection = {"audience":"role", "nodes":[{"id":node["id"], "revision":node["revision"], "role":"讲解员"}]}
        assert client.post(API, json=selection).status_code == 403
        assert client.post(API, json=dict(selection, key=key)).json == {"changed": 1}
        with psycopg.connect(demo) as db:
            db.execute("INSERT INTO kg_node(id,label,name) VALUES ('demo-review','Activity','请小朋友观察')")
            db.execute("INSERT INTO kg_node(id,label,subtype,name) VALUES ('rs-parent','Resource','Human','家长义工')")
        parent = rows(client)["rs-parent"]
        title = batch([parent], "role_text")
        title["nodes"][0]["role"] = "家长义工（参访带队）"
        for wrong in (None, key + "x"):
            assert client.post(API, json=dict(title, key=wrong)).status_code == 403
        assert client.post(API, json=dict(title, key=key)).json == {"changed": 1}
        node = rows(client)["demo-review"]
        preview = {"check":"preview", "id":node["id"], "revision":node["revision"]}
        for request in (preview, dict(preview, check="privacy"), batch([node], "reviewed")):
            assert client.post(API, json=request).status_code == 403
        assert client.post(API, json=dict(preview, key=key)).status_code == 200
        assert client.post(API, json=batch([node], "reviewed", key=key)).status_code == 200
    finally:
        with psycopg.connect(demo) as db:
            db.execute("DROP TABLE kg_ai_edge_access CASCADE")
            db.execute((ROOT / "db/ai_search.sql").read_text())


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
                                has_table_privilege(current_user,'kg_ai_candidate','SELECT'),
                                has_table_privilege(current_user,'kg_ai_screen','SELECT')
                            """).fetchone() == (False, False, False)
        assert conn.execute("""
            SELECT kg_ai_share('live','agent',jsonb_agg(jsonb_build_object('id',id,'revision',revision)))
            FROM kg_ai_status WHERE id='dye'
        """).fetchone() == (1,)
        assert conn.execute("SELECT status FROM kg_ai_status WHERE id='dye'").fetchone() == ('keyword',)


def test_health_is_scoped_read_only_and_empty(app, monkeypatch):
    monkeypatch.delenv("KG_SEARCH", raising=False)
    owner = login(app, "OWNER")
    check = {"check": "health"}
    for user in ("T01", "T03"):
        assert login(app, user).post(API, json=check).status_code == 403
    assert owner.post(API, json=check, headers={"X-KG-Account": "DEMO"}).status_code == 401
    assert owner.post(API, json=check, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("TRUNCATE kg_node CASCADE")
    response = owner.post(API, json=check)
    assert response.status_code == 200
    assert response.json["counts"] == dict(published=0, restricted=0, internal=0, shared=0, pending=0, ready=0)
    assert response.json["cases"] == []
    assert owner.post(API, json=dict(check, audience="agent", nodes=[])).status_code == 400
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("UPDATE kg_ai_scope SET scope='demo'")
    assert owner.post(API, json=check).status_code == 503


def test_health_counts_current_versions_and_missing_activity_details(app):
    import search_service
    from test_embed import StubModel

    owner = login(app, "OWNER")
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("TRUNCATE kg_node CASCADE")
        conn.execute("""INSERT INTO kg_node(id,label,name,props) VALUES
                     ('c','Case','扎染','{}'), ('a','Activity','捆扎','{"content":"  "}'),
                     ('b','Activity','浸染','{"content":"教学正文"}'),
                     ('r','Resource','棉布','{}'), ('x','Resource','联系电话','{}'),
                     ('w','Resource','排除','{}'), ('other','Case','其他','{}')""")
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('w')")
        conn.execute("""INSERT INTO kg_edge(id,src,dst,type) VALUES ('1','c','a','HAS_ACTIVITY'),
                     ('2','c','b','HAS_ACTIVITY'), ('3','c','r','USES_RESOURCE'),
                     ('4','other','c','RELATED_TO'), ('5','c','x','USES_RESOURCE')""")
    assert owner.post(API, json=batch([rows(owner)["c"]])).status_code == 200
    with psycopg.connect(kg.DSN) as conn:
        search_service.index_agent_documents(conn, "live", StubModel())
    assert owner.post(API, json=batch([rows(owner)["b"]])).status_code == 200
    before = rows(owner)
    result = owner.post(API, json={"check": "health"})
    assert result.json["counts"] == dict(published=7, restricted=2, internal=3, shared=2, pending=1, ready=1)
    cases = {c["id"]: c for c in result.json["cases"]}
    assert cases["c"] == dict(id="c", status="ready", activities=2, missing=1, unshared=4)
    assert cases["other"]["activities"] == cases["other"]["unshared"] == 0
    assert not any(s in str(result.json) for s in ("联系电话", "教学正文", "扎染", "revision"))
    assert rows(owner) == before
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("UPDATE kg_node SET name='新版本' WHERE id='c'")
    counts = owner.post(API, json={"check": "health"}).json["counts"]
    assert counts["internal"] == 4 and counts["ready"] == 0 and counts["shared"] == 1


def test_health_probes_only_local_search_with_fixed_text(app, monkeypatch):
    import search_service

    owner = login(app, "OWNER")
    calls = []

    def probe(scope, query):
        calls.append((scope, query))
        if len(calls) == 1:
            raise OSError("private socket path")
        return ["private result"]

    monkeypatch.setattr(search_service, "lookup", probe)
    monkeypatch.setenv("KG_SEARCH", "demo")
    check = {"check": "health"}
    assert owner.post(API, json=check).json["web_search"] == "off"
    monkeypatch.setenv("KG_SEARCH", "all")
    degraded = owner.post(API, json=check)
    assert degraded.json["web_search"] == "unavailable" and "private" not in degraded.text
    ok = owner.post(API, json=check)
    assert ok.json["web_search"] == "ok" and "private" not in ok.text
    assert calls == [("live", "活动")] * 2
