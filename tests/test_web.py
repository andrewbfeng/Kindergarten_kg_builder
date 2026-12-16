"""Cloud API. Graph tests use the same disposable database as test_db."""
import os
import pytest
from werkzeug.security import generate_password_hash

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
    import json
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
    import json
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
