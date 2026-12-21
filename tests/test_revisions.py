"""End-to-end ontology discovery and human review of published node changes."""
import os

import psycopg
import pytest

import webapp
from conftest import ROOT, kg, share, share_sample
from test_reviews import DRAFT, PATH, decision, issue, login, mcp, school


def test_ontology_describes_actual_draft_contract_and_activity_example(school, monkeypatch):
    token = issue(login(school, "T01"))
    tools = {t["name"]: t for t in mcp(token)["tools"]}
    assert "get_ontology" in tools and tools["get_ontology"]["annotations"]["readOnlyHint"]
    schema = mcp(token, "get_ontology", label="Activity")["structuredContent"]
    assert list(schema["labels"]) == ["Activity"]
    fields = {p["key"]: p for p in schema["labels"]["Activity"]["properties"]}
    assert set(fields) == {"name", "content", "question", "category", "organization"}
    assert fields["name"]["required"] and fields["content"]["type"] == "longtext"
    assert fields["organization"]["options"] == ["个别", "小组", "集体", "亲子"]
    assert "content" in schema["guidance"]
    assert not mcp(token, "save_draft", draft_id="visit", nodes=[schema["activity_example"]], edges=[])["isError"]
    full = mcp(token, "get_ontology")["structuredContent"]
    assert full["relationships"]["USES_RESOURCE"]["from"] == ["Case"]
    assert full["relationships"]["HAS_ACTIVITY"]["to"] == ["Activity"]
    assert full["relationships"]["HAS_ACTIVITY"]["properties"][0]["key"] == "sequence"
    assert full["relationships"]["PART_OF"]["sameLabel"]
    assert "teacher" not in str(full["labels"]["Case"]["properties"])
    assert mcp(token, "get_ontology", label="NotAClass")["isError"]
    monkeypatch.delenv("KG_MCP_DRAFTS")
    assert "get_ontology" not in {t["name"] for t in mcp(token)["tools"]}


def test_revision_tools_are_opt_in_and_versions_only_for_visible_nodes(school, monkeypatch):
    token = issue(login(school, "T01"))
    assert "propose_revision" not in {t["name"] for t in mcp(token)["tools"]}
    assert "base_version" not in mcp(token, "get_node", node_id="cs-nap")["structuredContent"]
    monkeypatch.setenv("KG_MCP_REVISIONS", "demo")
    assert "propose_revision" not in {t["name"] for t in mcp(token)["tools"]}
    monkeypatch.setenv("KG_MCP_REVISIONS", "live")
    with psycopg.connect(kg.DSN) as conn:
        conn.execute((ROOT / "db/mcp_revisions.sql").read_text())
        conn.execute("INSERT INTO kg_node(id,label,name) VALUES ('secret','Activity','未授权')")
    node = mcp(token, "get_node", node_id="cs-nap")["structuredContent"]
    assert node["base_version"] and "teacher" not in node["props"]
    assert mcp(token, "get_node", node_id="secret")["isError"]
    schema = mcp(token, "get_ontology", label="Case")["structuredContent"]
    assert "purpose" in schema["labels"]["Case"]["revision_fields"]
    assert "origin" not in schema["labels"]["Case"]["revision_fields"]
    assert "theme_network" not in schema["labels"]["Case"]["revision_fields"]


@pytest.fixture
def enabled(school, monkeypatch):
    monkeypatch.setenv("KG_MCP_REVISIONS", "live")
    with psycopg.connect(kg.DSN) as conn:
        conn.execute((ROOT / "db/mcp_revisions.sql").read_text())
        kg.upsert_graph(conn.cursor(), {
            "nodes": [{"id": f"act{i}", "label": "Activity",
                       "props": {"name": f"观察{i}", "question": "观察什么？", "dialogue": "园内记录"}}
                      for i in range(5)],
            "edges": [{"id": f"stage{i}", "type": "HAS_ACTIVITY", "from": "cs-nap", "to": f"act{i}",
                       "props": {"sequence": str(i + 1)}} for i in range(5)]})
        share(conn, "cs-nap", *(f"act{i}" for i in range(5)))
    return webapp.create_app()


def patch(token, i=0):
    n = mcp(token, "get_node", node_id=f"act{i}")["structuredContent"]
    return {"id": n["id"], "base_version": n["base_version"],
            "props": {"content": f"分组观察、记录蝴蝶的变化{i}"}}


def propose(token, updates, **kw):
    return mcp(token, "propose_revision", draft_id="butterfly", updates=updates, **kw)


def test_revision_is_a_private_versioned_draft_and_cannot_replace_an_addition(enabled):
    teacher = login(enabled, "T01")
    token = issue(teacher)
    other = issue(login(enabled, "T02"))
    before = teacher.get("/api/graph").json
    update = patch(token)
    result = propose(token, [update])
    assert not result["isError"], result
    assert result["structuredContent"] == {"draft_id": "butterfly", "revision": 1, "status": "pending"}
    tools = {t["name"]: t for t in mcp(token)["tools"]}
    assert not tools["propose_revision"]["annotations"]["readOnlyHint"]
    assert mcp(other, "list_drafts")["structuredContent"]["drafts"] == []
    assert propose(other, [update], revision=1)["isError"]
    assert mcp(token, "save_draft", **dict(DRAFT, draft_id="butterfly"), revision=1)["isError"]
    edited = dict(update, props={"question": "蝴蝶怎样取食？"})
    assert propose(token, [edited], revision=1)["structuredContent"]["revision"] == 2
    assert propose(token, [update], revision=1)["isError"]
    [draft] = mcp(token, "list_drafts")["structuredContent"]["drafts"]
    assert draft["graph"]["updates"] == [edited]
    assert "园内记录" not in str(draft)
    assert teacher.get("/api/graph").json == before
    assert "content" not in mcp(token, "get_node", node_id="act0")["structuredContent"]["props"]


def test_revision_rejects_deletion_hidden_or_unchanged_and_private_fields(enabled):
    token = issue(login(enabled, "T01"))
    first = patch(token)
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('act0')")
    assert propose(token, [first])["isError"]
    update = patch(token, 1)
    for invalid in ([], [update, update], [dict(update, base_version="stale")],
                    [dict(update, label="Case")], [dict(update, props={"dialogue": "私密"})],
                    [dict(update, props={"organization": "自由"})], [dict(update, props={"name": "改名"})],
                    [dict(update, props={"process": "无效"})], [dict(update, props={"content": "  "})],
                    [dict(update, props={"question": "观察什么？"})]):
        assert propose(token, invalid)["isError"], invalid
    assert not mcp(token, "save_draft", **dict(DRAFT, draft_id="butterfly"))["isError"]
    assert propose(token, [update], revision=1)["isError"]


def test_owner_self_review_preserves_revision_checks_and_requires_resharing(enabled):
    owner = login(enabled, "OWNER")
    token = issue(owner)
    update = patch(token)
    assert not propose(token, [update])["isError"]
    [row] = owner.get(PATH).json["drafts"]
    body = decision(row, "approve_revision")
    assert owner.post(PATH, json=body).status_code == 403
    assert owner.post(PATH, json=dict(decision(row), confirm_self_review=True)).status_code == 409
    assert owner.post(PATH, json=dict(body, confirm_self_review=True)).json == {"status": "approved"}
    assert mcp(token, "get_node", node_id="act0")["isError"]
    # An approved patch is not evidence that the author created its target.
    step = {"id": "new-step", "type": "HAS_ACTIVITY", "from": "cs-nap", "to": "act0"}
    result = mcp(token, "save_draft", draft_id="link", nodes=[], edges=[step])
    assert result["isError"] and "端点不可用" in result["content"][0]["text"]
    nodes = owner.get("/api/graph").json["graph"]["nodes"]
    assert next(n for n in nodes if n["id"] == "act0")["props"]["content"] == update["props"]["content"]


def test_reviewer_sees_only_changed_fields_and_can_reject(enabled):
    user, reviewer = login(enabled, "T03"), login(enabled, "OWNER")
    token = issue(user)
    update = patch(token)
    update["props"]["question"] = "怎样观察翅膀？"
    assert not propose(token, [update])["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert row["diff"] == [{"id": "act0", "label": "Activity", "name": "观察0",
                            "before": {"question": "观察什么？", "content": None}, "after": update["props"]}]
    assert "园内记录" not in str(row)
    assert user.post(PATH, json=decision(row, "approve_revision")).status_code == 403
    assert reviewer.post(PATH, json=decision(row, "reject")).status_code == 200
    assert propose(token, [update], revision=1)["isError"]
    assert mcp(token, "get_node", node_id="act0")["structuredContent"]["base_version"] == update["base_version"]


def test_five_activities_keep_ids_private_props_and_edges_then_require_new_approval(enabled):
    teacher, reviewer = login(enabled, "T01"), login(enabled, "T03")
    token = issue(teacher)
    before = teacher.get("/api/graph").json["graph"]
    updates = [patch(token, i) for i in range(5)]
    assert not propose(token, updates)["isError"]
    [draft] = reviewer.get(PATH).json["drafts"]
    assert len(draft["diff"]) == 5
    assert teacher.post(PATH, json=decision(draft, "approve_revision")).status_code == 403
    # A cached pre-revision Builder renders an empty addition without a diff.
    assert reviewer.post(PATH, json=decision(draft)).status_code == 409
    result = reviewer.post(PATH, json=decision(draft, "approve_revision"))
    assert result.status_code == 200, result.json
    assert reviewer.post(PATH, json=decision(draft, "approve_revision")).status_code == 409
    by_id = {n["id"]: n for n in before["nodes"]}
    for u in updates:
        by_id[u["id"]]["props"].update(u["props"])
    assert teacher.get("/api/graph").json["graph"] == before
    assert mcp(token, "get_node", node_id="act0")["isError"]
    assert not mcp(token, "get_node", node_id="cs-nap")["isError"]
    with psycopg.connect(kg.DSN) as conn:
        assert conn.execute("SELECT count(*) FROM kg_ai_access WHERE id LIKE 'act%' AND audience='internal'").fetchone() == (5,)
        share(conn, "act0")
    updated = mcp(token, "get_node", node_id="act0")["structuredContent"]
    assert updated["props"] == {"question": "观察什么？", **updates[0]["props"]}
    assert updated["base_version"] != updates[0]["base_version"]


def test_reapproval_even_with_identical_content_invalidates_entire_proposal(enabled, school):
    token = issue(login(enabled, "T01"))
    reviewer = login(enabled, "OWNER")
    updates = [patch(token, i) for i in range(2)]
    assert not propose(token, updates)["isError"]
    [draft] = reviewer.get(PATH).json["drafts"]
    assert login(school, "OWNER").post(PATH, json=decision(draft, "approve_revision")).status_code == 409
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("UPDATE kg_ai_access SET revision=gen_random_uuid() WHERE id='act1'")
    assert reviewer.post(PATH, json=decision(draft, "approve_revision")).status_code == 409
    [stale] = reviewer.get(PATH).json["drafts"]
    assert "conflict" in stale and "diff" not in stale
    assert patch(token) == updates[0]
    assert reviewer.post(PATH, json=decision(stale, "reject")).status_code == 200


def test_concurrent_revocation_between_check_and_publication_rolls_back(enabled, monkeypatch):
    token = issue(login(enabled, "T01"))
    reviewer = login(enabled, "OWNER")
    updates = [patch(token, i) for i in range(2)]
    assert not propose(token, updates)["isError"]
    [draft] = reviewer.get(PATH).json["drafts"]
    original = webapp.revision_diff

    def revoke_after_read(updates, rows):
        with psycopg.connect(kg.DSN) as conn:
            conn.execute("""UPDATE kg_ai_access SET revision=gen_random_uuid(),audience='internal',scope=NULL
                            WHERE id='act1'""")
        return original(updates, rows)

    monkeypatch.setattr(webapp, "revision_diff", revoke_after_read)
    assert reviewer.post(PATH, json=decision(draft, "approve_revision")).status_code == 409
    assert patch(token) == updates[0]
    assert "conflict" in reviewer.get(PATH).json["drafts"][0]


def test_wrong_activity_fields_point_back_to_the_contract_without_echoing_values(school):
    token = issue(login(school, "T01"))
    bad = {"id": "visit", "label": "Activity",
           "props": {"name": "参访", "purpose": "不应回显", "process": "不应回显"}}
    result = mcp(token, "save_draft", draft_id="visit", nodes=[bad], edges=[])
    assert result["isError"]
    message = result["content"][0]["text"]
    assert "get_ontology" in message and "content" in message
    assert "不应回显" not in message


def test_demo_self_review_isolated_from_live_and_requires_resharing(enabled, monkeypatch):
    import search_service
    from test_embed import StubModel

    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("needs disposable demo database")
    assert demo != kg.DSN
    baseline = login(enabled, "OWNER").get("/api/graph").json
    with monkeypatch.context() as changes:
        changes.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
        with kg.connect() as conn:
            for file in ("mcp_tokens", "mcp_drafts"):
                conn.execute((ROOT / f"db/{file}.sql").read_text())
            conn.execute("TRUNCATE kg_mcp_token, kg_mcp_draft, kg_node CASCADE")
            kg.upsert_graph(conn.cursor(), {"nodes": [
                {"id": "act0", "label": "Activity", "props": {"name": "观察"}}], "edges": []})
            share_sample(conn, "demo")
            conn.execute((ROOT / "db/mcp_revisions.sql").read_text())
            search_service.index_agent_documents(conn, "demo", StubModel())
    for key in ("KG_MCP_SCOPE", "KG_MCP_DRAFTS", "KG_MCP_REVISIONS", "KG_AI_SEARCH"):
        monkeypatch.setenv(key, "demo")
    monkeypatch.setenv("KG_MCP_DSN", demo)
    app = webapp.create_app()
    assert login(app, "OWNER").get(PATH).status_code == 404
    user = login(app, "DEMO")
    token = issue(user)
    assert {t["name"] for t in mcp(token)["tools"]} == {
        "get_ontology", "save_draft", "list_drafts", "propose_revision", "validate_draft", "check_connection",
        "search_nodes", "related_nodes", "get_node", "search_knowledge", "get_teaching_context"}
    assert mcp(token, "check_connection")["structuredContent"]["scope"] == "demo"
    assert not propose(token, [patch(token)])["isError"]
    [row] = user.get(PATH).json["drafts"]
    assert user.post(PATH, json=decision(row, "approve_revision")).status_code == 200
    assert mcp(token, "get_node", node_id="act0")["isError"]
    with psycopg.connect(demo) as conn:
        share(conn, "act0")
        assert conn.execute("SELECT embedding IS NULL FROM kg_ai_current").fetchone() == (True,)
        search_service.index_agent_documents(conn, "demo", StubModel())
        assert conn.execute("SELECT embedding IS NOT NULL FROM kg_ai_current").fetchone() == (True,)
    assert mcp(token, "search_nodes", query="蝴蝶")["structuredContent"]["nodes"][0]["id"] == "act0"
    assert login(enabled, "OWNER").get("/api/graph").json == baseline


def test_patch_preserves_stored_name_and_non_teaching_fields_on_legacy_records(enabled):
    # Imported records may keep name in its own column only.
    with psycopg.connect(kg.DSN) as conn:
        conn.execute("""INSERT INTO kg_node(id,label,name,props,created_by)
                        VALUES ('legacy','Resource','白布','{"private":"园内"}','T02')""")
        share(conn, "legacy")
    token = issue(login(enabled, "T01"))
    reviewer = login(enabled, "OWNER")
    node = mcp(token, "get_node", node_id="legacy")["structuredContent"]
    change = {"id": "legacy", "base_version": node["base_version"], "props": {"description": "棉质"}}
    assert not propose(token, [change])["isError"]
    [row] = reviewer.get(PATH).json["drafts"]
    assert reviewer.post(PATH, json=decision(row, "approve_revision")).status_code == 200
    with psycopg.connect(kg.DSN) as conn:
        name, props, author, body = conn.execute("SELECT name,props,created_by,content FROM kg_node WHERE id='legacy'").fetchone()
    assert name == "白布" and author == "T02"
    assert props == {"private": "园内", "description": "棉质"}
    assert "棉质" in body and "白布" in body


def test_revision_view_works_without_raw_graph_or_approval_table_privileges(enabled):
    with psycopg.connect(kg.DSN) as conn, conn.transaction(force_rollback=True):
        if not conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs disposable cluster administrator for SET ROLE")
        conn.execute("CREATE ROLE kg_revision_test NOLOGIN")
        conn.execute("INSERT INTO kg_ai_withheld VALUES ('act1')")
        assert not conn.execute("SELECT has_table_privilege('kg_revision_test','kg_mcp_editable','SELECT')").fetchone()[0]
        conn.execute("GRANT SELECT ON kg_mcp_editable TO kg_revision_test")
        conn.execute("SET LOCAL ROLE kg_revision_test")
        assert conn.execute("""SELECT has_table_privilege(current_user,'kg_ai_access','SELECT'),
                                     has_table_privilege(current_user,'kg_node','SELECT'),
                                     has_table_privilege(current_user,'kg_mcp_editable','UPDATE')
                            """).fetchone() == (False, False, False)
        rows = conn.execute("SELECT id,props,base_version FROM kg_mcp_editable WHERE id IN ('act0','act1')").fetchall()
        assert len(rows) == 1 and rows[0][:2] == ("act0", {"question": "观察什么？"}) and rows[0][2]
