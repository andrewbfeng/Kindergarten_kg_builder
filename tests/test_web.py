"""Cloud API. Graph tests use the same disposable database as test_db."""
import json
import os
import pytest
from werkzeug.security import generate_password_hash

import search_service
from conftest import kg
from webapp import create_app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("KG_WEB_SECRET", "test-only")
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("test-password"))
    return create_app().test_client()


def login(client):
    assert client.post("/login", data={"password": "test-password"}).status_code == 303


def test_access(client):
    assert client.get("/api/graph").status_code == 401
    assert client.put("/api/graph", json={}).status_code == 401
    assert client.post("/login", data={"password": "wrong"}).status_code == 401
    login(client)
    assert b'data-cloud="true"' in client.get("/").data
    assert client.put("/api/graph", data="bad").status_code == 415
    assert client.put("/api/graph", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.post("/logout").status_code == 303
    assert client.get("/api/graph").status_code == 401


@pytest.mark.skipif(not os.getenv("KG_TEST_DSN"), reason="needs disposable database")
def test_save_conflict_and_validation(client, monkeypatch, sample):
    monkeypatch.setattr(kg, "DSN", os.environ["KG_TEST_DSN"])
    kg.cmd_init(None)
    with kg.connect() as conn:
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
    login(client)
    original = client.get("/api/graph").json
    assert original["graph"] == {"nodes": [], "edges": []}
    data = dict(original, graph=sample)
    saved = client.put("/api/graph", json=data)
    assert saved.status_code == 200
    assert client.put("/api/graph", json=original).status_code == 409
    data = client.get("/api/graph").json
    assert data["version"] == saved.json["version"]
    assert len(data["graph"]["edges"]) == len(sample["edges"])
    data["graph"]["edges"][0]["to"] = "missing"
    assert client.put("/api/graph", json=data).status_code == 400
    data = client.get("/api/graph").json
    data["graph"]["nodes"][0]["props"] = {"name": "草稿"}
    data["graph"]["edges"].pop()
    assert client.put("/api/graph", json=data).status_code == 200
    current = client.get("/api/graph").json["graph"]
    assert current["nodes"][0]["props"]["name"] == "草稿"
    assert len(current["edges"]) == len(sample["edges"]) - 1


def test_codes_are_session_bound(monkeypatch):
    monkeypatch.setenv("KG_WEB_SECRET", "test")
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("owner"))
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=kg_demo")
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({
        key: generate_password_hash(key+"-secret") for key in ("T01", "DEMO")
    }))
    client = create_app().test_client()
    assert client.post("/login", data={"password": "T02-secret"}).status_code == 401
    assert client.post("/login", data={"password": "DEMO-secret"}).status_code == 303
    assert b'data-account="DEMO"' in client.get("/").data
    assert client.get("/api/graph", headers={"X-KG-Account": "T01"}).status_code == 401
    assert client.post("/login", data={"password": "T01-secret"}).status_code == 303
    assert b'data-account="T01"' in client.get("/").data
    assert client.put("/api/graph", headers={"X-KG-Account": "DEMO"}, json={}).status_code == 401
    monkeypatch.setenv("KG_ACCESS_HASHES", "{}")
    revoked = create_app().test_client()
    revoked.set_cookie("session", client.get_cookie("session").value)
    assert revoked.get("/api/graph").status_code == 401


def test_two_teachers_share_graph_and_demo_is_independent(monkeypatch, sample):
    live = os.getenv("KG_TEST_DSN")
    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not live or not demo:
        if os.getenv("GITHUB_ACTIONS") == "true":
            pytest.fail("CI must set KG_TEST_DSN and KG_TEST_DEMO_DSN for the isolation test")
        pytest.skip("needs two disposable databases")
    assert live != demo
    for database in (demo, live):
        monkeypatch.setattr(kg, "DSN", database)
        kg.cmd_init(None)
        with kg.connect() as conn:
            conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
    monkeypatch.setenv("KG_WEB_SECRET", "test")
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("owner"))
    monkeypatch.setenv("KG_DEMO_DSN", demo)
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({
        key: generate_password_hash(key+"-code") for key in ("T01", "T02", "DEMO")
    }))
    app = create_app()
    a, b, preview = [app.test_client() for _ in range(3)]
    for client, name in zip([a, b, preview], ["T01", "T02", "DEMO"]):
        assert client.post("/login", data={"password": name+"-code"}).status_code == 303
    empty = a.get("/api/graph").json
    data = dict(empty, graph=sample)
    assert a.put("/api/graph", json=data).status_code == 200
    assert len(b.get("/api/graph").json["graph"]["nodes"]) == 20
    assert preview.get("/api/graph?account=T01").json["graph"]["nodes"] == []
    assert preview.put("/api/graph", json=data).status_code == 200
    for client, status in ((b, 403), (preview, 200)):
        current = client.get("/api/graph").json
        assert client.put("/api/graph", json=dict(current, graph=empty["graph"])).status_code == status
    assert len(a.get("/api/graph").json["graph"]["nodes"]) == 20
    assert not preview.get("/api/graph").json["graph"]["nodes"]


def test_search_requires_session_and_defaults_off(client, monkeypatch):
    monkeypatch.delenv("KG_SEARCH", raising=False)
    assert client.post("/api/search", json={"q": "午睡"}).status_code == 401
    login(client)
    assert b'data-search="true"' not in client.get("/").data
    assert client.post("/api/search", json={"q": "午睡"}).json == {"ids": [], "available": False}


def test_search_uses_session_scope_and_rollout(client, monkeypatch):
    calls = []
    monkeypatch.setattr(search_service, "lookup", lambda scope, q: calls.append((scope, q)) or [scope])
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({
        name: generate_password_hash(name + "-code") for name in ("T01", "DEMO")
    }))
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=kg_demo")
    monkeypatch.setenv("KG_SEARCH", "demo")
    browser = create_app().test_client()
    for name, scope in (("DEMO", "demo"), ("T01", "live")):
        assert browser.post("/login", data={"password": name + "-code"}).status_code == 303
        assert (b'data-search="true"' in browser.get("/").data) == (name == "DEMO")
        data = {"q": " 午睡 ", "scope": "live" if name == "DEMO" else "demo"}
        assert browser.post("/api/search", json=data, headers={"X-KG-Account": "OWNER"}).status_code == 401
        if name == "T01":
            assert browser.post("/api/search", json=data).json["available"] is False
            monkeypatch.setenv("KG_SEARCH", "all")
        reply = browser.post("/api/search", json=data)
        assert reply.json == {"ids": [scope], "available": True}
        assert reply.headers["Cache-Control"] == "no-store"
    assert calls == [("demo", "午睡"), ("live", "午睡")]


def test_search_rejects_invalid_queries_before_inference(client, monkeypatch):
    monkeypatch.setenv("KG_SEARCH", "all")
    monkeypatch.setattr(search_service, "lookup", lambda *_: pytest.fail("must not run inference"))
    login(client)
    for body in ([], {}, {"q": 1}, {"q": "  "}, {"q": "字" * 257}):
        assert client.post("/api/search", json=body).status_code == 400


@pytest.mark.parametrize("failure", [FileNotFoundError, TimeoutError, ValueError])
def test_search_falls_back_when_service_unavailable(client, monkeypatch, failure):
    def unavailable(*args):
        raise failure("sensitive details")

    monkeypatch.setenv("KG_SEARCH", "all")
    monkeypatch.setattr(search_service, "lookup", unavailable)
    login(client)
    result = client.post("/api/search", json={"q": "午睡"})
    assert result.status_code == 200 and result.json == {"ids": [], "available": False}


def test_busy_model_leaves_a_web_thread_free_for_saves(client, monkeypatch):
    login(client)
    monkeypatch.setenv("KG_SEARCH", "all")
    calls = []

    def lookup(scope, query):
        calls.append(query)
        if len(calls) == 1:
            # Another request arrives before the first inference returns.
            with client.application.test_client() as second:
                second.set_cookie("session", client.get_cookie("session").value)
                response = second.post("/api/search", json={"q": "同时搜索"})
                assert response.json == {"ids": [], "available": False}
        return ["cs-nap"]

    monkeypatch.setattr(search_service, "lookup", lookup)
    assert client.post("/api/search", json={"q": "午睡"}).json["ids"] == ["cs-nap"]
    assert calls == ["午睡"]


@pytest.mark.skipif(not os.getenv("KG_TEST_DSN"), reason="needs disposable database")
def test_activity_save_validates_choices_and_keeps_addresses(client, monkeypatch):
    monkeypatch.setattr(kg, "DSN", os.environ["KG_TEST_DSN"])
    kg.cmd_init(None)
    with kg.connect() as conn:
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
    login(client)
    data = client.get("/api/graph").json
    case = {"name": "了解蝴蝶", "case_format": "主题活动"}
    activity = {"name": "看纪录片", "organization": "集体", "videos": ["s3://archive/a,b.mp4"]}
    data["graph"] = {
        "nodes": [{"id": "c", "label": "Case", "props": case}, {"id": "a", "label": "Activity", "props": activity}],
        "edges": [{"id": "e", "type": "HAS_ACTIVITY", "from": "c", "to": "a", "props": {"sequence": "1"}}],
    }
    for props, key, bad in [(activity, "organization", "其他"), (case, "case_format", "其他"),
                            (activity, "videos", "x"), (activity, "videos", ["data:video/mp4;base64,AAA"])]:
        original = props[key]
        props[key] = bad
        assert client.put("/api/graph", json=data).status_code == 400, key
        props[key] = original
    assert client.put("/api/graph", json=data).status_code == 200
    saved = client.get("/api/graph").json["graph"]
    assert next(n for n in saved["nodes"] if n["id"] == "a")["props"] == activity
    assert next(n for n in saved["nodes"] if n["id"] == "c")["props"]["case_format"] == "主题式活动"
    with kg.connect() as conn:
        assert conn.execute("SELECT props->>'case_format' FROM kg_node WHERE id='c'").fetchone() == ("主题式活动",)
    assert saved["edges"] == data["graph"]["edges"]


@pytest.mark.skipif(not os.getenv("KG_TEST_DSN"), reason="needs disposable database")
def test_case_network_round_trip_and_search_text(client, monkeypatch):
    monkeypatch.setattr(kg, "DSN", os.environ["KG_TEST_DSN"])
    kg.cmd_init(None)
    with kg.connect() as conn:
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
    login(client)
    data = client.get("/api/graph").json
    props = {"name": "了解虹桥", "origin": "散步时发现了拱桥", "purpose": "探索结构",
             "maturity": "结项", "summary_reflection": "孩子提出增加桥墩"}
    data["graph"]["nodes"].append({"id": "bridge", "label": "Case", "props": props})
    for bad in ("桥", [{"title": "问题", "ideas": [1]}], [{"ideas": []}]):
        props["theme_network"] = bad
        assert client.put("/api/graph", json=data).status_code == 400
    props["theme_network"] = [{"title": "关键问题", "ideas": ["桥为什么会塌？", "怎样加固？"]}]
    assert client.put("/api/graph", json=data).status_code == 200
    assert client.get("/api/graph").json["graph"]["nodes"][0]["props"] == props
    with kg.connect() as conn:
        content, = conn.execute("SELECT content FROM kg_node WHERE id = 'bridge'").fetchone()
    assert "关键问题：桥为什么会塌？、怎样加固？" in content
    assert props["origin"] in content and props["summary_reflection"] in content


@pytest.mark.skipif(not os.getenv("KG_TEST_DSN"), reason="needs disposable database")
def test_only_resource_scope_accepts_a_boolean(client, monkeypatch):
    monkeypatch.setattr(kg, "DSN", os.environ["KG_TEST_DSN"])
    kg.cmd_init(None)
    with kg.connect() as conn:
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
    login(client)
    data = client.get("/api/graph").json
    resource = {"id": "r", "label": "Resource", "subtype": "Human", "props": {"name": "消防员"}}
    data["graph"]["nodes"].append(resource)
    for flag in (True, False):
        resource["props"]["is_community"] = flag
        result = client.put("/api/graph", json=data)
        assert result.status_code == 200
        data = client.get("/api/graph").json
        resource = data["graph"]["nodes"][0]
        assert resource["subtype"] == "Human"
        assert resource["props"]["is_community"] is flag
    for value in ("true", "false", 1, 0, None, []):
        resource["props"]["is_community"] = value
        assert client.put("/api/graph", json=data).status_code == 400
    resource["props"].update(is_community=True, description=False)
    assert client.put("/api/graph", json=data).status_code == 400
    resource.update(label="Philosophy", subtype="CoreValue", props={"name": "探索", "is_community": True})
    assert client.put("/api/graph", json=data).status_code == 400


@pytest.mark.skipif(not os.getenv("KG_TEST_DSN"), reason="needs disposable database")
def test_course_graph_rejects_incompatible_editor_and_invalid_subtype(client, monkeypatch, curriculum):
    monkeypatch.setattr(kg, "DSN", os.environ["KG_TEST_DSN"])
    kg.cmd_init(None)
    with kg.connect() as conn:
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
        kg.upsert_graph(conn.cursor(), curriculum)
    login(client)
    saved = client.get("/api/graph").json
    headers = {"X-KG-Ontology": kg.ONTOLOGY["version"]}
    old = client.get("/api/graph").json
    next(n for n in old["graph"]["nodes"] if n["id"] == "goal")["props"].pop("domain")
    assert client.put("/api/graph", json=old).status_code == 409
    next(n for n in old["graph"]["nodes"] if n["id"] == "need")["subtype"] = "CoreValue"
    assert client.put("/api/graph", json=old, headers=headers).status_code == 400
    assert client.get("/api/graph").json == saved
    assert client.put("/api/graph", json=saved, headers=headers).status_code == 200
