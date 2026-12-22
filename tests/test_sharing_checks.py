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


def inspect_node(node, check="preview", **extra):
    return {"check": check, "id": node["id"], "revision": node["revision"], **extra}


def test_person_warning_allows_only_individual_versioned_review(upgraded):
    import ai_access
    owner = login(upgraded, "OWNER")
    teacher = login(upgraded, "T01")
    token = issue(teacher)
    with kg.connect() as db:
        activity(db, "show", "幼儿A建议每个小朋友都画一幅画。", dialogue="园内原话")
        activity(db, "other", "请小朋友展示作品")
        activity(db, "mixed", "每个小朋友", question="138 0000 0000")
        activity(db, "legacy", "每个小朋友")
        db.execute("UPDATE kg_ai_access SET audience='agent',scope='live',teaching_reviewed=true WHERE id='legacy'")
        db.execute((ROOT / "db/ai_search.sql").read_text())
        db.execute((ROOT / "db/ai_sharing.sql").read_text())
        assert not db.execute("SELECT 1 FROM kg_ai_current WHERE id='legacy'").fetchone()
        assert not any(n['eligible'] for n in ai_access.snapshot(db, "live") if n["id"] == "show")
    data = rows(owner)
    node = data["show"]
    assert node["manual_review"] and node["fields"] is None
    assert "画一幅" not in str(rows(teacher))
    assert teacher.post(API, json=inspect_node(node)).status_code == 403
    preview = owner.post(API, json=inspect_node(node)).json
    assert preview["fields"] == {"content": "幼儿A建议每个小朋友都画一幅画。"}
    assert "园内原话" not in str(preview)
    assert not preview["model_enabled"]
    assert owner.post(API, json=inspect_node(node, "privacy")).status_code == 409
    assert mcp(token, "get_node", node_id="show")["isError"]
    assert owner.post(API, json=batch([node])).status_code == 409
    assert owner.post(API, json=batch([node, data["other"]], "reviewed")).status_code == 400
    for key in ("mixed", "legacy"):
        assert not data[key]["manual_review"]
        assert owner.post(API, json=inspect_node(data[key])).status_code == 409
        assert owner.post(API, json=batch([data[key]], "reviewed")).status_code == 409
    assert owner.post(API, json=batch([node], "reviewed")).json == {"changed": 1}
    assert not mcp(token, "get_node", node_id="show")["isError"]
    with kg.connect() as db:
        assert not next(n for n in ai_access.snapshot(db, "live") if n["id"] == "show")["eligible"]
    assert owner.post(API, json=batch([rows(owner)["show"]], "internal")).status_code == 200
    again = rows(owner)["show"]
    assert again["manual_review"] and again["revision"] != node["revision"]
    assert owner.post(API, json=batch([again], "reviewed")).status_code == 200
    with kg.connect() as db:
        db.execute("UPDATE kg_node SET name='新展示' WHERE id='show'")
    assert mcp(token, "get_node", node_id="show")["isError"]
    assert owner.post(API, json=batch([again], "reviewed")).status_code == 409
    assert owner.post(API, json=inspect_node(again)).status_code == 409


def test_optional_model_uses_projection_only_and_never_grants(upgraded, monkeypatch):
    import json
    import http.client
    import webapp

    calls = []
    class Connection:
        def __init__(self, host, timeout):
            assert host == 'review.test' and timeout == 7

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/v1/chat/completions")
            assert headers["Authorization"] == "Bearer private-key"
            payload = json.loads(body)
            assert payload["model"] == "test-model"
            calls.append(json.loads(payload["messages"][-1]["content"]))

        def getresponse(self):
            return self

        status = 200

        def read(self, limit):
            assert limit < 100000
            return json.dumps({"choices":[{"message":{"content":'{"risk":"identity"}'}}]}).encode()

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
    for key, val in dict(BASE_URL="https://review.test/v1/", API_KEY="private-key",
                         MODEL="test-model", TIMEOUT="7").items():
        monkeypatch.setenv("KG_AI_REVIEW_" + key, val)
    with kg.connect() as db:
        activity(db, "lesson", "观察记录", dialogue="机密", photos=["园内"])
        activity(db, "hard", "电话", dialogue="机密")
        activity(db, "other", "每个小朋友")
        activity(db, "later", "合作")
        human(db)
    for enabled, url in [("false", "https://review.test/v1"), ("true", "http://review.test/v1"),
                         ("true", "https://user:pass@review.test/v1")]:
        monkeypatch.setenv("KG_AI_REVIEW_ENABLED", enabled)
        monkeypatch.setenv("KG_AI_REVIEW_BASE_URL", url)
        user = login(webapp.create_app(), "OWNER")
        assert user.post(API, json=inspect_node(rows(user)["other"], "privacy")).status_code == 409
    monkeypatch.setenv("KG_AI_REVIEW_BASE_URL", "https://review.test/v1/")
    app = webapp.create_app()
    owner = login(app, "OWNER")
    data = rows(owner)
    lesson = data["lesson"]
    req = inspect_node(lesson, "privacy")
    assert login(app, "T01").post(API, json=req).status_code == 403
    assert owner.post(API, json=dict(req, fields={})).status_code == 400
    for key in ("hard", "rs-helper"):
        assert owner.post(API, json=inspect_node(data[key], "privacy")).status_code == 409
    assert not calls
    result = owner.post(API, json=req)
    assert result.status_code == 200 and result.json["hint"] == "identity"
    assert "private-key" not in result.text and "机密" not in result.text
    assert calls == [dict(name="观察", label="Activity", subtype=None, fields={"content":"观察记录"})]
    reviewed = rows(owner)["lesson"]
    assert reviewed["manual_review"] and reviewed["audience"] == "internal"
    assert owner.post(API, json=req).status_code == 409 and len(calls) == 1
    assert owner.post(API, json=batch([reviewed])).status_code == 409
    assert owner.post(API, json=inspect_node(reviewed)).json["hint"] == "identity"
    assert owner.post(API, json=batch([reviewed], "reviewed")).status_code == 200

    for status, body in [(302, b""), (200, b"malformed"), (200, b"x"*65537),
                         (200, json.dumps({"choices":[{"message":{"content":'{"risk":"clear","text":"private-key"}'}}]}).encode())]:
        monkeypatch.setattr(Connection, "status", status)
        monkeypatch.setattr(Connection, "read", lambda self, limit: body)
        fallback = owner.post(API, json=inspect_node(rows(owner)["other"], "privacy"))
        assert fallback.json["hint"] == "unavailable" and "private-key" not in fallback.text

    def failure(self, limit):
        raise TimeoutError("private-key")
    monkeypatch.setattr(Connection, "read", failure)
    fallback = owner.post(API, json=inspect_node(rows(owner)["other"], "privacy"))
    assert fallback.json["hint"] == "unavailable" and "private-key" not in fallback.text
    assert owner.post(API, json=batch([rows(owner)["other"]], "reviewed")).status_code == 200

    def concurrent(self, limit):
        with kg.connect() as db:
            db.execute("UPDATE kg_node SET name='另一版' WHERE id='later'")
        return b'{"choices":[{"message":{"content":"{\\"risk\\":\\"clear\\"}"}}]}'
    monkeypatch.setattr(Connection, "read", concurrent)
    assert owner.post(API, json=inspect_node(data["later"], "privacy")).status_code == 409
    assert rows(owner)["later"]["status"] == "internal"


def test_preview_privileges_and_scoped_grant(upgraded):
    import pytest
    with kg.connect() as db, db.transaction(force_rollback=True):
        if not db.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]:
            pytest.skip("needs disposable cluster administrator for SET ROLE")
        activity(db, "demo-art", "其他小朋友")
        db.execute("CREATE ROLE kg_preview_test NOLOGIN")
        assert db.execute("""SELECT has_table_privilege('kg_preview_test','kg_ai_preview','SELECT'),
                            has_function_privilege('kg_preview_test','kg_ai_note(text,text,text,text)','EXECUTE')
                         """).fetchone() == (False, False)
        db.execute("GRANT SELECT ON kg_ai_preview,kg_ai_status TO kg_preview_test")
        db.execute("GRANT EXECUTE ON FUNCTION kg_ai_note(text,text,text,text),kg_ai_share(text,text,jsonb) TO kg_preview_test")
        db.execute("SET LOCAL ROLE kg_preview_test")
        rev, = db.execute("SELECT revision FROM kg_ai_preview WHERE id='demo-art'").fetchone()
        assert db.execute("SELECT kg_ai_note('demo','demo-art',%s,'pending')", (rev,)).fetchone() == (None,)
        pending, = db.execute("SELECT kg_ai_note('live','demo-art',%s,'pending')", (rev,)).fetchone()
        assert pending and pending != rev
        ready, = db.execute("SELECT kg_ai_note('live','demo-art',%s,'clear')", (pending,)).fetchone()
        assert db.execute("SELECT manual_review FROM kg_ai_status WHERE id='demo-art'").fetchone() == (True,)
        assert db.execute("SELECT kg_ai_share('live','reviewed',%s)",
                          (Jsonb([dict(id="demo-art",revision=ready)]),)).fetchone() == (1,)


def role_text(node, title):
    return dict(role(node, title), audience="role_text")


def test_human_resource_only_exposes_reviewed_title_and_purpose(upgraded):
    owner = login(upgraded, "OWNER")
    token = issue(login(upgraded, "T01"))
    title = "园内水电工师傅（材料与结构咨询）"
    with kg.connect() as db:
        human(db, "rs-worker")
        human(db, "rs-parent-volunteers")
        db.execute("UPDATE kg_node SET name=%s WHERE id='rs-worker'", (title,))
        db.execute("""INSERT INTO kg_edge(id,type,src,dst)
                      VALUES ('assist','USES_RESOURCE','cs-nap','rs-worker')""")
    data = rows(owner)
    for key, text in (("rs-worker", title), ("rs-parent-volunteers", "家长义工（参访带队）")):
        request = role_text(data[key], text)
        assert owner.post(API, json=request).json == {"changed": 1}
        assert owner.post(API, json=request).status_code == 409
        shared = rows(owner)[key]
        assert shared["shared_role"] == text and shared["fields"] == {}
        public = mcp(token, "get_node", node_id=key)["structuredContent"]
        assert public["name"] == text and public["props"] == {}
        assert all(s not in str(public) for s in ("陈老师", "仅内部", "园内备注"))
        with kg.connect() as db:
            assert db.execute("SELECT body,fields FROM kg_ai_current WHERE id=%s",
                              (key,)).fetchone() == (text, {})
    assert rows(owner)["rs-parent-volunteers"]["name"] == "陈老师"
    assert title in str(mcp(token, "search_nodes", query="材料与结构咨询")["structuredContent"])
    assert mcp(token, "related_nodes", node_id="rs-worker")["structuredContent"]["edges"] == []
    assert owner.post(API, json=select(edge_rows(owner)["assist"])).json == {"changed": 1}
    assert title in str(mcp(token, "related_nodes", node_id="cs-nap")["structuredContent"])
    assert owner.post(API, json=batch([rows(owner)["rs-worker"]], "internal")).json == {"changed": 1}
    assert mcp(token, "get_node", node_id="rs-worker")["isError"]
    assert owner.post(API, json=role_text(rows(owner)["rs-worker"], "水电工")).json == {"changed": 1}
    assert mcp(token, "related_nodes", node_id="rs-worker")["structuredContent"]["edges"] == []
    with kg.connect() as db:
        db.execute("UPDATE kg_node SET content='新备注' WHERE id='rs-worker'")
    assert mcp(token, "get_node", node_id="rs-worker")["isError"]


def test_reviewed_title_must_be_safe_and_individually_authorized(upgraded):
    owner = login(upgraded, "OWNER")
    with kg.connect() as db:
        for key in ("rs-helper", "rs-other", "rs-blocked", "rs-13800000000"):
            human(db, key)
        db.execute("INSERT INTO kg_ai_withheld VALUES ('rs-blocked')")
    data = rows(owner)
    row = data["rs-helper"]
    safe = "家长义工（参访带队）"
    for user in ("T01", "T03"):
        assert login(upgraded, user).post(API, json=role_text(row, safe)).status_code == 403
    for key in ("rs-blocked", "rs-13800000000", "cs-nap"):
        assert owner.post(API, json=role_text(data[key], safe)).status_code == 409
    bulk = role_text(row, safe)
    bulk["nodes"].extend(role_text(data["rs-other"], safe)["nodes"])
    assert owner.post(API, json=bulk).status_code == 400
    assert owner.post(API, json=role(row, safe)).status_code == 409
    for bad in ("陈老师", "张三爸爸", "电话 １２３４", "助教 138 0000 0000", "工人138_0000_0000",
                "志愿者＠example.org", "https://test.org", "  ", "工" * 81, "岗位\n备注"):
        assert owner.post(API, json=role_text(row, bad)).status_code == 422
    assert rows(owner)["rs-helper"]["revision"] == row["revision"]
    with kg.connect() as db:
        # A previous non-preset value without an explicit approval must stay private.
        db.execute("UPDATE kg_ai_access SET audience='agent',scope='live',role_name=%s WHERE id='rs-helper'", (safe,))
        assert not db.execute("SELECT 1 FROM kg_ai_current WHERE id='rs-helper'").fetchone()


def test_role_preserves_teaching_punctuation_through_mcp(upgraded):
    owner = login(upgraded, "OWNER")
    token = issue(login(upgraded, "T01"))
    with kg.connect() as db:
        human(db)
    for title in ("蝴蝶谷工作人员／讲解员（客座专家，“请进来”）",
                  "讲解员【自然课】：《蝴蝶》——‘走出去’、「请进来」；观察！提问？记录……。"):
        request = role_text(rows(owner)["rs-helper"], title)
        assert owner.post(API, json=request).json == {"changed": 1}
        public = mcp(token, "get_node", node_id="rs-helper")["structuredContent"]
        assert public["name"] == title and public["props"] == {}
        assert owner.post(API, json=batch([rows(owner)["rs-helper"]], "internal")).status_code == 200


def test_role_diagnostics_are_specific_private_and_not_overridable(upgraded):
    owner = login(upgraded, "OWNER")
    with kg.connect() as db:
        human(db)
    row = rows(owner)["rs-helper"]
    for title, reason in [
        ("讲解员（１３８—００００，００００）", "phone"),
        ("讲解员（110101，19900101，000X）", "identity"),
        ("讲解员 邮箱：a＠example.org", "email"),
        ("讲解员 https：／／school.example", "link"),
        ("讲解员 example.org", "link"),
        ("讲解员（微“信”）", "contact"),
        ("带班老师（电话 123）", "contact"),
        ("带班老师（138·0000·0000）", "phone"),
        ("助教 12345", "digits"),
        ("讲解员\n带队", "line"),
        ("讲解员（“请进来”）★", "symbol:11"),
        ("讲解员\u200b", "symbol:4"),
        ("“……”", "empty"),
        ("教" * 81, "length"),
    ]:
        for audience in ("role_text", "role_reviewed"):
            result = owner.post(API, json=dict(role_text(row, title), audience=audience))
            assert result.status_code == 422
            assert result.json == {"reason": reason}
    assert rows(owner)["rs-helper"]["revision"] == row["revision"]


def test_role_person_warning_needs_individual_admin_confirmation(upgraded):
    owner = login(upgraded, "OWNER")
    teacher = login(upgraded, "T01")
    with kg.connect() as db:
        human(db)
        human(db, "rs-other")
    row = rows(owner)["rs-helper"]
    for name in ("“张”老师", "李‘爸爸’", "张《老师》"):
        assert owner.post(API, json=role_text(row, name)).json == {"reason": "person"}
    title = "带班老师（活动组织）"
    request = role_text(row, title)
    assert owner.post(API, json=request).json == {"reason": "person"}
    assert rows(owner)["rs-helper"]["revision"] == row["revision"]
    confirmed = dict(request, audience="role_reviewed")
    assert teacher.post(API, json=confirmed).status_code == 403
    bulk = dict(confirmed, nodes=confirmed["nodes"] + role_text(rows(owner)["rs-other"], title)["nodes"])
    assert owner.post(API, json=bulk).status_code == 400
    assert owner.post(API, json=dict(role_text(rows(owner)["cs-nap"], title), audience="role_reviewed")).status_code == 409
    assert owner.post(API, json=confirmed).json == {"changed": 1}
    assert rows(owner)["rs-helper"]["shared_role"] == title
    assert owner.post(API, json=confirmed).status_code == 409
    with kg.connect() as db:
        db.execute("UPDATE kg_node SET name='已更新' WHERE id='rs-helper'")
        assert not db.execute("SELECT 1 FROM kg_ai_source WHERE id='rs-helper'").fetchone()
