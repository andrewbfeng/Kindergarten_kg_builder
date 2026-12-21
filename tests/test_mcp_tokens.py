"""Personal MCP credentials, using only the disposable test databases."""
import hashlib
import json
import os
import secrets

import psycopg
import pytest
from werkzeug.security import generate_password_hash

from conftest import ROOT, kg
from webapp import create_app

PATH = "/api/mcp-token"


def login(app, account):
    client = app.test_client()
    assert client.post("/login", data={"password": account + "-test"}).status_code == 303
    return client


def headers(account, **extra):
    return {"X-KG-Account": account, **extra}


@pytest.fixture
def website(monkeypatch):
    monkeypatch.setenv("KG_WEB_SECRET", secrets.token_hex())
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("OWNER-test"))
    monkeypatch.setenv("KG_ACCESS_HASHES", json.dumps({
        k: generate_password_hash(k + "-test") for k in ("T01", "T02", "DEMO")
    }))
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=unused")
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    return create_app()


def test_management_requires_current_session_explicit_account_and_same_origin(website, monkeypatch):
    for method in ("GET", "POST", "PUT", "DELETE"):
        assert website.test_client().open(PATH, method=method, headers=headers("T01")).status_code == 401
    teacher = login(website, "T01")
    assert b'data-mcp="true"' in teacher.get("/").data
    for method in ("GET", "POST", "PUT", "DELETE"):
        for h in ({}, headers("T02"), headers("T01", **{"Sec-Fetch-Site": "cross-site"})):
            assert teacher.open(PATH, method=method, headers=h).status_code in (401, 403)
    demo = login(website, "DEMO")
    assert b'data-mcp="true"' not in demo.get("/").data
    assert demo.post(PATH, headers=headers("DEMO")).status_code == 404
    monkeypatch.delenv("KG_MCP_SCOPE")
    disabled = login(create_app(), "OWNER")
    assert b'data-mcp="true"' not in disabled.get("/").data
    assert disabled.post(PATH, headers=headers("OWNER")).status_code == 404


def prepare_table(dsn):
    with psycopg.connect(dsn) as conn:
        conn.execute((ROOT / "db/mcp_tokens.sql").read_text())
        conn.execute("TRUNCATE kg_mcp_token")


@pytest.fixture
def live(monkeypatch):
    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    prepare_table(dsn)
    monkeypatch.setattr(kg, "DSN", dsn)
    return dsn


def test_one_secret_per_account_shown_once(website, live):
    seen = set()
    for account in ("OWNER", "T01", "T02"):
        client = login(website, account)
        h = headers(account)
        assert client.get(PATH, headers=h).json == {"current": None}
        issue = client.post(PATH + "?account=OWNER", headers=h, json={"account": "OWNER"})
        assert issue.status_code == 201 and issue.headers["Cache-Control"] == "no-store"
        token = issue.json["token"]
        assert len(token) >= 43 and token not in seen
        seen.add(token)
        assert client.post(PATH, headers=h).status_code == 409
        current = client.get(PATH + "?account=T02", headers=h)
        assert current.json == {"current": issue.json["current"]}
        assert token not in current.text and current.json["current"]["suffix"] == token[-4:]
        digest = hashlib.sha256(token.encode()).hexdigest()
        assert digest not in current.text
        with psycopg.connect(live) as conn:
            row = conn.execute("SELECT to_jsonb(t) FROM kg_mcp_token t WHERE account=%s", (account,)).fetchone()[0]
            assert row["digest"] == digest and token not in str(row)


def match(account, current):
    return headers(account, **{"If-Match": '"' + current["generation"] + '"'})


def test_reset_and_revoke_require_own_current_generation(website, live):
    a, b = login(website, "T01"), login(website, "T02")
    first = a.post(PATH, headers=headers("T01")).json
    other = b.post(PATH, headers=headers("T02")).json
    old = match("T01", first["current"])
    for method in ("PUT", "DELETE"):
        for h in (headers("T01"), match("T01", other["current"]), headers("T01", **{"If-Match": "*"})):
            assert a.open(PATH, method=method, headers=h).status_code == 409
    second = a.put(PATH, headers=old)
    assert second.status_code == 201 and second.json["token"] != first["token"]
    assert a.put(PATH, headers=old).status_code == 409
    assert a.delete(PATH, headers=old).status_code == 409
    assert a.delete(PATH, headers=match("T01", second.json["current"])).status_code == 204
    assert a.get(PATH, headers=headers("T01")).json == {"current": None}
    assert b.get(PATH, headers=headers("T02")).json == {"current": other["current"]}


def test_isolated_demo_gate_only_manages_demo_tokens(website, live, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT / "deploy/demo"))
    import demo_gate

    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("requires disposable DEMO database")
    assert live != demo
    prepare_table(demo)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("KG_DEMO_DSN", demo)
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    (tmp_path / "signer").write_text(os.environ["KG_WEB_SECRET"])
    (tmp_path / "stamp").write_text(json.loads(os.environ["KG_ACCESS_HASHES"])["DEMO"])
    monkeypatch.setattr(demo_gate, "configure_database", lambda: None)
    gate = demo_gate.create_app().test_client()
    for who in ("T01", "DEMO"):
        client = login(website, who)
        gate.set_cookie("session", client.get_cookie("session").value)
        if who != "DEMO":
            assert gate.post(PATH, headers=headers(who)).status_code in (401, 403)
    assert b'data-mcp="true"' in gate.get("/").data
    result = gate.post(PATH, headers=headers("DEMO"))
    assert result.status_code == 201
    with psycopg.connect(live) as conn:
        assert conn.execute("SELECT count(*) FROM kg_mcp_token").fetchone() == (0,)
    with psycopg.connect(demo) as conn:
        assert conn.execute("SELECT account FROM kg_mcp_token").fetchall() == [("DEMO",)]


def test_http_auth_resolves_account_and_rechecks_revocation(website, live, monkeypatch, caplog):
    import asyncio
    import httpx
    import kg_mcp

    a, b = login(website, "T01"), login(website, "T02")
    first = a.post(PATH, headers=headers("T01")).json
    other = b.post(PATH, headers=headers("T02")).json
    monkeypatch.setenv("KG_MCP_DSN", live)
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)
    app = kg_mcp.create_app()
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    wrong_scope = kg_mcp.create_app()
    caplog.set_level("INFO", logger="kg_mcp")

    async def run():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000"
        ) as client:
            async def check(secret, expected):
                res = await client.post("/mcp", headers={"Authorization": "Bearer " + secret,
                                        "Accept": "application/json, text/event-stream"},
                                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert res.status_code == expected
                assert secret not in res.text and secret not in caplog.text

            await check(first["token"], 200)
            assert "account=T01" in caplog.text
            await check(other["token"], 200)
            assert "account=T02" in caplog.text
            await check("kg_" + secrets.token_urlsafe(32), 401)
            second = a.put(PATH, headers=match("T01", first["current"])).json
            await check(first["token"], 401)
            await check(second["token"], 200)
            a.delete(PATH, headers=match("T01", second["current"]))
            await check(second["token"], 401)
            await check(other["token"], 200)
        async with wrong_scope.router.lifespan_context(wrong_scope), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wrong_scope),
                base_url="http://127.0.0.1:8000") as client:
            await check(other["token"], 401)

    asyncio.run(run())


def test_shared_server_token_is_no_longer_accepted(monkeypatch):
    import kg_mcp
    monkeypatch.setenv("KG_MCP_DSN", "dbname=test")
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    monkeypatch.setenv("KG_MCP_TOKEN", secrets.token_urlsafe(32))
    with pytest.raises(ValueError, match="KG_MCP_TOKEN"):
        kg_mcp.create_app()


def test_database_outage_is_safe_and_does_not_expose_diagnostics(website, monkeypatch, caplog):
    import asyncio
    import httpx
    import kg_mcp

    def offline(*args, **kwargs):
        raise psycopg.OperationalError("private-database-details")

    monkeypatch.setattr(psycopg, "connect", offline)
    client = login(website, "T01")
    response = client.post(PATH, headers=headers("T01"))
    assert response.status_code == 503
    assert "private-database-details" not in response.text + caplog.text
    monkeypatch.setattr(kg_mcp, "token_account", offline)
    monkeypatch.setenv("KG_MCP_DSN", "dbname=test")
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)
    app = kg_mcp.create_app()

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as http:
            auth = ("Authorization", "Bearer kg_" + secrets.token_urlsafe(32))
            assert (await http.post("/mcp", headers=[auth, auth])).status_code == 401
            result = await http.post("/mcp", headers=[auth])
            assert result.status_code == 503
            assert "private-database-details" not in result.text + caplog.text
    asyncio.run(run())


CLIENTS = "/api/agent-clients"


@pytest.fixture
def named(website, live, monkeypatch):
    monkeypatch.setenv("KG_AGENT_CLIENTS", "live")
    monkeypatch.setenv("KG_MCP_DSN", live)
    monkeypatch.setenv("KG_MCP_DRAFTS", "live")
    return create_app()


def test_named_management_is_scoped_opt_in_and_legacy_safe(website, named, live):
    h = headers("T01")
    assert login(website, "T01").post(CLIENTS, headers=h).status_code == 404
    a, b = login(named, "T01"), login(named, "T02")
    assert a.post(CLIENTS, json={"name": "test"}).status_code == 403
    assert b.get(CLIENTS, headers=h).status_code == 401
    with psycopg.connect(live) as db:
        db.execute((ROOT / "db/agent_clients.sql").read_text())
        db.execute("TRUNCATE kg_agent_client")
    assert b'data-clients="true"' in a.get("/").data
    legacy = a.post(PATH, headers=h).json
    for bad in ({"name": ""}, {"name": "a", "days": 0}, {"name": "b", "access": "publish"},
                {"name": "c", "account": "T02"}):
        assert a.post(CLIENTS, headers=h, json=bad).status_code == 400
    one = a.post(CLIENTS, headers=h, json={"name": "Codex"})
    assert one.status_code == 201 and one.headers["Cache-Control"] == "no-store"
    assert a.post(CLIENTS, headers=h, json={"name": "Codex"}).status_code == 409
    second = a.post(CLIENTS, headers=h, json={"name": "WorkBuddy", "days": 7, "access": "write"}).json
    listing = a.get(CLIENTS, headers=h)
    clients = listing.json["clients"]
    assert [c["access"] for c in clients] == ["read", "write"]
    assert one.json["token"] not in listing.text and second["token"] not in listing.text
    assert clients[0]["expires_at"] and clients[0]["suffix"] == one.json["token"][-4:]
    assert b.get(CLIENTS, headers=headers("T02")).json == {"clients": []}
    body = {"id": clients[0]["id"]}
    assert b.delete(CLIENTS, headers=headers("T02"), json=body).status_code == 409
    assert a.delete(CLIENTS, headers=h, json=body).status_code == 204
    assert a.get(CLIENTS, headers=h).json == {"clients": clients[1:]}
    assert a.get(PATH, headers=h).json["current"] == legacy["current"]


def test_named_mcp_permissions_expiry_revocation_and_audit(named, live, monkeypatch, caplog):
    import asyncio
    import httpx
    import kg_mcp
    with psycopg.connect(live) as db:
        db.execute((ROOT / "db/agent_clients.sql").read_text())
        db.execute("TRUNCATE kg_agent_client")
    a = login(named, "T01")
    credentials = [a.post(CLIENTS, json={"name": "private-"+level, "access": level},
                          headers=headers("T01")).json for level in ("read", "drafts", "write")]
    caplog.set_level("INFO", logger="kg_mcp")
    app = kg_mcp.create_app()
    monkeypatch.setenv("KG_MCP_SCOPE", "demo")
    monkeypatch.setenv("KG_AGENT_CLIENTS", "demo")
    wrong = kg_mcp.create_app()

    async def run():
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            async def ask(i, tool=None):
                body = dict(jsonrpc="2.0", id=1, method="tools/list")
                if tool:
                    args = {} if tool == "check_connection" else {"query": "private-text"}
                    body.update(method="tools/call", params=dict(name=tool, arguments=args))
                return await client.post("/mcp", headers={
                    "Authorization": "Bearer "+credentials[i]["token"],
                    "Accept": "application/json, text/event-stream"}, json=body)
            for i in (2, 0, 1):
                response = await ask(i)
                assert response.status_code == 200
                tools = {t["name"] for t in response.json()["result"]["tools"]}
                assert ("save_draft" in tools) == (i == 2)
                assert ("validate_draft" in tools) == (i == 2)
                assert ("list_drafts" in tools) == (i > 0)
                assert "check_connection" in tools
                status = (await ask(i, "check_connection")).json()["result"]["structuredContent"]
                assert status["scope"] == "live" and set(status["tools"]) == tools
                assert set(status) == {"scope", "tools", "server_time", "summary_only"}
                assert status["summary_only"] == (i > 0)
            denied = (await ask(0, "save_draft")).json()["result"]
            for index in (0, 1):
                check = (await ask(index, "validate_draft")).json()["result"]
                assert check["isError"] and "权限" in str(check)
            assert denied["isError"] and "权限" in str(denied)
            with psycopg.connect(live) as db:
                db.execute("""UPDATE kg_agent_client SET created_at=now()-interval '2 days',
                              expires_at=now()-interval '1 day' WHERE id=%s""", (credentials[1]["id"],))
            assert (await ask(1)).status_code == 401
            def revoke():
                return a.delete(CLIENTS, headers=headers("T01"), json={"id": credentials[0]["id"]})
            assert (await asyncio.to_thread(revoke)).status_code == 204
            results = await asyncio.gather(ask(0), ask(2), ask(0))
            assert [r.status_code for r in results] == [401, 200, 401]
        async with wrong.router.lifespan_context(wrong), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=wrong), base_url="http://localhost:8000") as client:
            assert (await ask(2)).status_code == 401

    asyncio.run(run())
    assert "operation=save_draft result=denied" in caplog.text
    assert credentials[0]["id"] in caplog.text
    assert not any(c["token"] in caplog.text for c in credentials)
    assert "private-text" not in caplog.text and "private-read" not in caplog.text
