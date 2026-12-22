"""Exercise the #97 upgrade on an isolated graph. Leave legacy migration tests independent."""
import os

import psycopg
import pytest

from conftest import ROOT, kg
from test_ai_sharing import API, app, batch, rows
from test_reviews import PATH, decision, issue, login, mcp, school

MIGRATION = ROOT / "db/ai_relationships.sql"


@pytest.fixture
def upgraded(app, monkeypatch):
    monkeypatch.setenv("KG_AI_SEARCH", "live")
    with psycopg.connect(os.environ["KG_TEST_DSN"]) as db:
        previous = db.execute("SELECT * FROM kg_ai_link ORDER BY id").fetchall()
        db.execute(MIGRATION.read_text())
        assert db.execute("SELECT * FROM kg_ai_link ORDER BY id").fetchall() == previous
    try:
        yield app
    finally:
        with psycopg.connect(os.environ["KG_TEST_DSN"]) as db:
            db.execute("DROP TABLE kg_ai_edge_access CASCADE")
            db.execute((ROOT / "db/ai_search.sql").read_text())


def test_second_teacher_adds_resource_without_losing_shared_case(upgraded):
    owner = login(upgraded, "OWNER")
    a, b = [issue(login(upgraded, name)) for name in ("T01", "T02")]

    def publish(token, key, nodes, edges):
        result = mcp(token, "save_draft", draft_id=key, nodes=nodes, edges=edges)
        assert not result["isError"]
        assert owner.get(PATH).json["independent_links"] is True
        [draft] = owner.get(PATH).json["drafts"]
        assert owner.post(PATH, json=decision(draft)).status_code == 200

    publish(a, "case", [{"id":"dye", "label":"Case", "props":{"name":"有趣的扎染","purpose":"观察"}}], [])
    assert owner.post(API, json=batch([rows(owner)["dye"]])).status_code == 200
    before = rows(owner)["dye"]
    publish(b, "more", [{"id":"cotton","label":"Resource","props":{"name":"棉布"}}],
            [{"id":"cotton-link","from":"dye","to":"cotton","type":"USES_RESOURCE"}])
    assert not mcp(b, "get_node", node_id="dye")["isError"]
    assert rows(owner)["dye"]["revision"] == before["revision"]
    assert owner.post(API, json=batch([rows(owner)["cotton"]])).status_code == 200
    assert mcp(b, "related_nodes", node_id="dye")["structuredContent"]["edges"] == []
    assert mcp(b, "related_nodes", node_id="cotton")["structuredContent"]["edges"] == []
    assert mcp(b, "get_teaching_context", topic="扎染")["structuredContent"]["relations"] == []
    cases = owner.post(API, json={"check": "health"}).json["cases"]
    report = next(c for c in cases if c["id"] == "dye")
    assert report["unshared"] == 0 and report["hidden_links"] == 1
    assert owner.post(API, json=select(edge_rows(owner)["cotton-link"])).status_code == 200
    assert mcp(b, "get_teaching_context", topic="扎染")["structuredContent"]["relations"] == [
        {"src": "dye", "type": "USES_RESOURCE", "dst": "cotton"}]


def test_migrate_only_visible_links_preserve_vector_and_reset_changed_link(upgraded):
    with kg.connect() as db:
        key, src, dst = db.execute("SELECT id,src,dst FROM kg_ai_link LIMIT 1").fetchone()
        db.execute("""INSERT INTO kg_ai_vector
                      SELECT id,fingerprint,array_fill(1.0, ARRAY[1024])::vector
                      FROM kg_ai_source WHERE id=%s""", (src,))
        def check(visible):
            assert db.execute("SELECT embedding IS NOT NULL FROM kg_ai_current WHERE id=%s", (src,)).fetchone() == (True,)
            assert bool(db.execute("SELECT 1 FROM kg_ai_link WHERE id=%s", (key,)).fetchone()) == visible
        db.execute("UPDATE kg_edge SET props=props WHERE id=%s", (key,))
        check(True)
        db.execute("UPDATE kg_edge SET props=props || '{\"note\":\"new\"}' WHERE id=%s", (key,))
        check(False)
        db.execute(MIGRATION.read_text())
        check(False)
        db.execute("DELETE FROM kg_edge WHERE id=%s", (key,))
        check(False)
        db.execute("TRUNCATE kg_edge")
        check(False)
        assert not db.execute("SELECT * FROM kg_ai_edge_access").fetchall()


def edge_rows(client):
    return {e["id"]: e for e in client.get(API).json["edges"]}


def test_legacy_review_and_outdated_relationship_page(app):
    owner = login(app, "OWNER")
    assert not owner.get(PATH).json.get("independent_links")
    assert owner.post(API, json=select({"id": "old", "revision": "v1"})).status_code == 409


def select(*edges, audience="agent"):
    return {"audience": audience, "edges": [{"id": r["id"], "revision": r["revision"]} for r in edges]}


def test_relation_grant_is_independent_scoped_atomic_and_reviewed(upgraded):
    owner = login(upgraded, "OWNER")
    teacher = login(upgraded, "T01")
    token = issue(teacher)
    first, second = list(edge_rows(owner).values())[:2]
    assert first["status"] == "shared"
    assert set(first) == {"id","src","type","dst","status","revision"}
    revoke = select(first, audience="internal")
    for role in ("T01", "T03"):
        assert login(upgraded, role).post(API, json=revoke).status_code == 403
    assert owner.post(API, json=dict(revoke, nodes=[])).status_code == 400
    assert owner.post(API, json=revoke).json == {"changed": 1}
    assert owner.post(API, json=select(second, first, audience="internal")).status_code == 409
    assert edge_rows(owner)[second["id"]] == second
    key = first["id"]
    fresh = edge_rows(owner)[key]
    assert fresh["status"] == "internal"
    assert owner.post(API, json=select(first)).status_code == 409
    assert owner.post(API, json=select(fresh)).json == {"changed": 1}
    src = first["src"]
    def visible():
        return [e for e in mcp(token, "related_nodes", node_id=src, limit=20)["structuredContent"]["edges"]
                if e["dst"] == first["dst"] and e["type"] == first["type"]]
    assert visible()
    assert owner.post(API, json=batch([rows(owner)[src]], "internal")).status_code == 200
    assert not visible()
    blocked = edge_rows(owner)[key]
    assert blocked["status"] == "blocked"
    assert owner.post(API, json=select(blocked)).status_code == 409
    assert owner.post(API, json=batch([rows(owner)[src]])).status_code == 200
    assert not visible()
    assert owner.post(API, json=select(blocked)).status_code == 409
    assert owner.post(API, json=select(edge_rows(owner)[key])).status_code == 200
    assert visible()


def test_no_grants_on_migration_for_hidden_endpoints_or_reruns(upgraded):
    owner = login(upgraded, "OWNER")
    edge = next(iter(edge_rows(owner).values()))
    assert owner.post(API, json=select(edge, audience="internal")).status_code == 200
    with kg.connect() as db:
        db.execute((ROOT / "db/ai_search.sql").read_text())
        db.execute(MIGRATION.read_text())
        assert not db.execute("SELECT 1 FROM kg_ai_link WHERE id=%s", (edge["id"],)).fetchone()
        db.execute("UPDATE kg_edge SET props=props || '{\"private\":true}' WHERE id=%s", (edge["id"],))
    assert rows(owner)[edge["src"]]["audience"] == "agent"
    assert edge_rows(owner)[edge["id"]]["status"] == "internal"


def test_hidden_link_before_install_does_not_appear_when_endpoint_shared(app):
    with psycopg.connect(kg.DSN) as db, db.transaction(force_rollback=True):
        key, dst = db.execute("SELECT id,dst FROM kg_ai_link LIMIT 1").fetchone()
        db.execute("INSERT INTO kg_ai_withheld VALUES (%s)", (dst,))
        db.execute(MIGRATION.read_text())
        db.execute("DELETE FROM kg_ai_withheld WHERE id=%s", (dst,))
        db.execute(MIGRATION.read_text())
        assert not db.execute("SELECT 1 FROM kg_ai_link WHERE id=%s", (key,)).fetchone()
        assert db.execute("SELECT status FROM kg_ai_edge_status WHERE id=%s", (key,)).fetchone() == ("internal",)


def test_web_role_can_revoke_a_temporarily_hidden_link(upgraded):
    with psycopg.connect(kg.DSN) as db, db.transaction(force_rollback=True):
        if not db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs disposable cluster administrator for SET ROLE")
        key, dst = db.execute("SELECT id,dst FROM kg_ai_link LIMIT 1").fetchone()
        db.execute("INSERT INTO kg_ai_withheld VALUES (%s)", (dst,))
        db.execute("CREATE ROLE kg_edge_test NOLOGIN")
        assert db.execute("""SELECT has_table_privilege('kg_edge_test','kg_ai_edge_status','SELECT'),
            has_function_privilege('kg_edge_test','kg_ai_share_edges(text,text,jsonb)','EXECUTE')
        """).fetchone() == (False, False)
        db.execute("GRANT SELECT ON kg_ai_edge_status TO kg_edge_test")
        db.execute("GRANT EXECUTE ON FUNCTION kg_ai_share_edges(text,text,jsonb) TO kg_edge_test")
        db.execute("SET LOCAL ROLE kg_edge_test")
        assert db.execute("""SELECT has_table_privilege(current_user,'kg_ai_edge_access','UPDATE'),
            has_table_privilege(current_user,'kg_ai_edge_access','SELECT')""").fetchone() == (False, False)
        assert db.execute("SELECT status FROM kg_ai_edge_status WHERE id=%s", (key,)).fetchone() == ("suspended",)
        assert db.execute("""SELECT kg_ai_share_edges('live','internal',
            jsonb_agg(jsonb_build_object('id',id,'revision',revision)))
            FROM kg_ai_edge_status WHERE id=%s""", (key,)).fetchone() == (1,)
        db.execute("RESET ROLE")
        db.execute("DELETE FROM kg_ai_withheld WHERE id=%s", (dst,))
        assert not db.execute("SELECT 1 FROM kg_ai_link WHERE id=%s", (key,)).fetchone()
