"""Only the school website can explain why a projection was withheld."""
import psycopg
from psycopg.types.json import Jsonb

from conftest import ROOT, kg
from test_ai_relationships import edge_rows, select, upgraded
from test_ai_sharing import API, app, batch, rows
from test_reviews import issue, login, mcp, school


def activity(db, key, content, name="观察", **props):
    db.execute("INSERT INTO kg_node(id,label,name,props) VALUES (%s,'Activity',%s,%s)",
               (key, name, Jsonb(dict(content=content, **props))))


def test_school_explains_fields_without_returning_private_values(app):
    teacher = login(app, "T01")
    with kg.connect() as db:
        activity(db, "child", "王小明小朋友", question="138\u200b0000 0000")
        activity(db, "shape", {"secret": "private"})
        activity(db, "link", "https://private.test")
        activity(db, "large", "衣" * 4094)
        activity(db, "blank", "绘画", name="  ")
        activity(db, "split", "000000", name="13800")
        activity(db, "safe", "画画", photos=["https://private.test"])
        activity(db, "excluded", "王老师")
        db.execute("INSERT INTO kg_ai_withheld VALUES ('excluded')")
    data = rows(teacher)
    for key, code, field in [
        ("child", "person", "content"), ("child", "contact", "question"),
        ("shape", "format", "content"), ("link", "link", "content"),
        ("large", "length", "body"), ("blank", "empty", "name"), ("split", "contact", "body")
    ]:
        node = data[key]
        assert node["status"] == "restricted" and node["fields"] is None
        assert {"code": code, "field": field} in node["checks"]
    assert data["safe"]["checks"] == [] and data["safe"]["status"] == "internal"
    assert data["excluded"]["checks"] == [{"code": "withheld", "field": "node"}]
    assert all(s not in str(data) for s in ("王小明", "138\\u200b", "private", "王老师"))
    token = issue(teacher)
    assert mcp(token, "get_node", node_id="child")["isError"]
    assert "checks" not in str(mcp(token, "get_node", node_id="cs-nap"))


def test_teaching_phrases_need_fresh_review_and_never_mask_contacts(app):
    owner = login(app, "OWNER")
    with kg.connect() as db:
        for key, text in [
            ("ok", "引导小朋友观察蝴蝶，请老师准备材料。"),
            ("name", "请张老师准备"), ("parent", "李 爸爸"), ("child", "王小明小朋友观察"),
            ("mixed", "引导小朋友观察后联系张老师"), ("address", "请老师准备，家庭住址"),
            ("old", "请老师准备材料"), ("phone", "请老师准备 １３８－００００－００００")
        ]:
            activity(db, key, text)
        db.execute("UPDATE kg_ai_access SET audience='agent',scope='live' WHERE id='old'")
        db.execute((ROOT / "db/ai_search.sql").read_text())
        assert not db.execute("SELECT 1 FROM kg_ai_current WHERE id='old'").fetchone()
    current = rows(owner)
    assert current["ok"]["status"] == "internal"
    for key in ("name", "parent", "child", "mixed", "address", "old", "phone"):
        assert current[key]["status"] == "restricted"
    assert current["old"]["checks"] == [{"code": "review", "field": "node"}]
    assert owner.post(API, json=batch([current["old"]], "internal")).status_code == 200
    assert owner.post(API, json=batch([current["ok"], rows(owner)["old"]])).json == {"changed": 2}
    with psycopg.connect(kg.DSN) as db:
        assert db.execute("SELECT count(*) FROM kg_ai_current WHERE id IN ('ok','old')").fetchone() == (2,)
        db.execute("UPDATE kg_node SET props='{}' WHERE id='child'")
    assert rows(owner)["child"]["status"] == "internal"


def human(db, key="rs-helper"):
    db.execute("""INSERT INTO kg_node(id,label,subtype,name,props,content)
                  VALUES (%s,'Resource','Human','陈老师',%s,'园内备注')""",
               (key, Jsonb({"description": "仅内部", "owner": "陈老师", "is_community": True})))


def role(node, title="家长志愿者"):
    return {"audience": "role", "nodes": [{"id": node["id"], "revision": node["revision"], "role": title}]}


def test_anonymous_role_is_single_reviewed_projection_everywhere(upgraded, monkeypatch):
    monkeypatch.setenv("KG_MCP_REVISIONS", "live")
    owner = login(upgraded, "OWNER")
    teacher = login(upgraded, "T01")
    token = issue(teacher)
    with kg.connect() as db:
        db.execute((ROOT / "db/mcp_revisions.sql").read_text())
        human(db)
        db.execute("""INSERT INTO kg_edge(id,type,src,dst)
                      VALUES ('assist','USES_RESOURCE','cs-nap','rs-helper')""")
    name = "rs-helper"
    row = rows(owner)[name]
    assert row["status"] == "restricted" and row["checks"] == [{"code": "human", "field": "node"}]
    assert "家长志愿者" in row["role_options"]
    assert owner.post(API, json=batch([row])).status_code == 409
    assert teacher.post(API, json=role(row)).status_code == 403
    assert owner.post(API, json=role(row, "陈老师")).status_code == 409
    assert owner.post(API, json=role(rows(owner)["cs-nap"])).status_code == 409
    assert owner.post(API, json=role(row)).json == {"changed": 1}
    assert owner.post(API, json=role(row)).status_code == 409
    shared = rows(owner)[name]
    assert shared["shared_role"] == "家长志愿者" and shared["fields"] == {}
    public = mcp(token, "get_node", node_id=name)["structuredContent"]
    assert public["name"] == "家长志愿者" and public["props"] == {}
    update = {"id": name, "base_version": public["base_version"], "props": {"description": "覆盖"}}
    assert mcp(token, "propose_revision", draft_id="bad", updates=[update])["isError"]
    with kg.connect() as db:
        assert db.execute("SELECT name,body,fields FROM kg_ai_source WHERE id=%s",
                          (name,)).fetchone() == ("家长志愿者", "家长志愿者", {})
    assert not mcp(token, "search_nodes", query="陈老师")["structuredContent"]["nodes"]
    assert mcp(token, "related_nodes", node_id=name)["structuredContent"]["edges"] == []
    assert owner.post(API, json=select(edge_rows(owner)["assist"])).json == {"changed": 1}
    for tool, args in [("related_nodes", {"node_id": "cs-nap"}),
                       ("get_teaching_context", {"topic": "午睡"})]:
        result = mcp(token, tool, **args)["structuredContent"]
        assert "家长志愿者" in str(result)
        assert all(s not in str(result) for s in ("陈老师", "仅内部", "园内备注", "checks"))
    assert owner.post(API, json=batch([shared], "internal")).json == {"changed": 1}
    assert mcp(token, "get_node", node_id=name)["isError"]
    assert owner.post(API, json=role(rows(owner)[name])).json == {"changed": 1}
    assert mcp(token, "related_nodes", node_id=name)["structuredContent"]["edges"] == []
    with kg.connect() as db:
        db.execute("UPDATE kg_node SET name='新名称' WHERE id=%s", (name,))
    assert mcp(token, "get_node", node_id=name)["isError"]


def test_role_blocks_unsafe_identifiers_withholding_and_bulk(upgraded):
    owner = login(upgraded, "OWNER")
    with kg.connect() as db:
        for key in ("rs-张老师", "rs-13800000000", "rs-138_0000_0000", "rs-blocked", "rs-one", "rs-two"):
            human(db, key)
        db.execute("INSERT INTO kg_ai_withheld VALUES ('rs-blocked')")
    data = rows(owner)
    for key in ("rs-张老师", "rs-13800000000", "rs-138_0000_0000", "rs-blocked"):
        assert not data[key]["role_options"]
        assert owner.post(API, json=role(data[key])).status_code == 409
    bulk = role(data["rs-one"])
    bulk["nodes"].extend(role(data["rs-two"])["nodes"])
    assert owner.post(API, json=bulk).status_code == 400
    assert rows(owner)["rs-one"]["audience"] == "internal"


def test_mismatched_grant_hides_preview_and_cannot_be_reapproved(app):
    owner = login(app, "OWNER")
    with kg.connect() as db:
        db.execute("UPDATE kg_ai_access SET scope='demo' WHERE id='cs-nap'")
    row = rows(owner)["cs-nap"]
    assert row["checks"] == [{"code": "scope", "field": "node"}]
    assert row["fields"] is None and row["status"] == "restricted"
    assert owner.post(API, json=batch([row])).status_code == 409
