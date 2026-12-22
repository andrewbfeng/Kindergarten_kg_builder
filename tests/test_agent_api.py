"""Identical credentials, approved projection and query semantics on both transports."""
import argparse
import asyncio
import hashlib
import json
import os
import secrets

import httpx
import psycopg
import pytest

import kg_mcp
from conftest import ROOT, SAMPLE_PATH, kg, share_sample

BASE = "/api/v1/knowledge/"
CASES = {
    "search": ("search_knowledge", {"query": "午睡"}),
    "node": ("get_node", {"node_id": "cs-nap"}),
    "related": ("related_nodes", {"node_id": "cs-nap"}),
    "context": ("get_teaching_context", {"topic": "午睡"}),
}


@pytest.fixture
def api(monkeypatch):
    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    monkeypatch.setattr(kg, "DSN", dsn)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    key = "kg_" + secrets.token_urlsafe(32)
    with psycopg.connect(dsn) as db:
        share_sample(db)
        for script in ("mcp_tokens", "agent_clients"):
            db.execute((ROOT / f"db/{script}.sql").read_text())
        db.execute("TRUNCATE kg_mcp_token, kg_agent_client")
        db.execute("""INSERT INTO kg_agent_client (account,name,access,digest,suffix,expires_at)
                      VALUES ('T01','test','read',%s,%s,now()+interval '1 hour')""",
                   (hashlib.sha256(key.encode()).hexdigest(), key[-4:]))
        db.execute("UPDATE kg_ai_access SET audience='internal',scope=NULL WHERE id='cs-blocks'")
    monkeypatch.setenv("KG_MCP_DSN", dsn)
    for setting in ("KG_MCP_SCOPE", "KG_AGENT_CLIENTS", "KG_AI_SEARCH", "KG_AGENT_API"):
        monkeypatch.setenv(setting, "live")
    return {"Authorization": "Bearer " + key, "Accept": "application/json, text/event-stream"}


def test_api_matches_mcp_and_rejects_private_nodes(api, monkeypatch):
    async def run():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            assert (await client.post(BASE+"node", json={})).status_code == 401
            client.headers.update(api)
            for path, (name, args) in CASES.items():
                result = await client.post(BASE+path, json=args)
                assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
                rpc = await client.post("/mcp", json=dict(jsonrpc="2.0", id=1, method="tools/call",
                                                         params=dict(name=name, arguments=args)))
                assert rpc.json()["result"]["structuredContent"] == result.json()
                assert "cs-blocks" not in result.text
                if path == "context":
                    assert result.json()["cases"][0]["source"].startswith("/#kg=live")
                    assert result.json()["mode"] == "keyword"
            first = await client.post(BASE+"related", json={"node_id":"cs-nap","page_size":1})
            assert len(first.json()["edges"]) == 1 and first.headers["X-Next-Offset"] == "1"
            second = await client.post(BASE+"related", json={"node_id":"cs-nap","page_size":1,"offset":1})
            assert first.json() != second.json()
            assert (await client.post(BASE+"node", json={"node_id":"cs-blocks"})).status_code == 404
            for data in ({"query":"test", "scope":"demo"}, {"limit":21, "query":"a"},
                         {"query":" "}, {"query":"a","access":"write"}):
                assert (await client.post(BASE+"search", json=data)).status_code == 400
            assert (await client.post(BASE+"node", json={"node_id":"x"*17000})).status_code == 413
            assert (await client.post(BASE+"save_draft", json={})).status_code == 404
            assert (await client.post("/api/mcp-token", json={})).status_code == 404
            assert (await client.post(BASE+"node", json={}, headers={"Origin":"https://other.invalid"})).status_code == 403
            with psycopg.connect(os.environ["KG_MCP_DSN"]) as db:
                db.execute("DELETE FROM kg_agent_client")
            assert (await client.post(BASE+"search", json={"query":"a"})).status_code == 401
    asyncio.run(run())


def test_api_disabled_or_wrong_database(api, monkeypatch):
    async def run():
        for graph, enabled, status in (("live", "", 404), ("demo", "demo", 401)):
            monkeypatch.setenv("KG_AGENT_API", enabled)
            for key in ("KG_MCP_SCOPE", "KG_AGENT_CLIENTS", "KG_AI_SEARCH"):
                monkeypatch.setenv(key, graph)
            app = kg_mcp.create_app()
            async with app.router.lifespan_context(app), httpx.AsyncClient(headers=api,
                    transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
                assert (await client.post(BASE+"node", json={"node_id":"cs-nap"})).status_code == status
    asyncio.run(run())


def test_idle_authenticated_get_does_not_starve_mcp_and_rest(api, monkeypatch):
    monkeypatch.setenv("KG_MCP_MAX_INFLIGHT", "1")

    async def run():
        app = kg_mcp.create_app()
        started = asyncio.Event()
        statuses = []

        async def observed(scope, receive, send):
            async def monitor(message):
                if scope["method"] == "GET" and message["type"] == "http.response.start":
                    statuses.append(message["status"])
                    started.set()
                await send(message)
            await app(scope, receive, monitor)

        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=observed), base_url="http://localhost:8000") as client:
            assert (await client.get("/mcp")).status_code == 401
            statuses.clear()
            started.clear()
            idle = asyncio.create_task(client.get("/mcp", headers={**api, "Accept": "text/event-stream"}))
            try:
                await asyncio.wait_for(started.wait(), 3)
                reply = await client.post("/mcp", headers={**api, "Accept":"application/json, text/event-stream"},
                                          json={"jsonrpc":"2.0", "id":1, "method":"tools/list"})
                assert reply.status_code == 200 and reply.json()["result"]["tools"]
                assert (await client.post(BASE+"node", headers=api, json={"node_id":"cs-nap"})).status_code == 200
                assert statuses == [405] and (await idle).headers["allow"] == "POST"
            finally:
                idle.cancel()
                await asyncio.gather(idle, return_exceptions=True)
    asyncio.run(run())


def test_rest_busy_and_auth_errors_are_safe(api, monkeypatch):
    async def run():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            denied = await client.post(BASE+"search", json={})
            assert denied.status_code == 401 and denied.json() == {"error":"unauthorized"}
            async def busy(*args):
                raise kg_mcp.Busy("private")
            monkeypatch.setattr(kg_mcp, "authenticate", busy)
            res = await client.post(BASE+"search", headers=api, json={})
            assert res.status_code == 503 and res.headers["Retry-After"] == "1"
            assert res.json() == {"error":"unavailable"}
    asyncio.run(run())


def test_contract_and_function_call(api, monkeypatch):
    from examples import function_calling
    from generate_openapi import contract
    schema = json.loads((ROOT/"docs/openapi.json").read_text())
    assert schema == contract()
    assert {p.removeprefix(BASE) for p in schema["paths"]} == set(CASES)
    spec = function_calling.tool()
    assert api["Authorization"] not in str(spec)
    assert spec["function"]["name"] == "search_knowledge"
    import jsonschema
    for name, (op, data) in CASES.items():
        post = schema["paths"][BASE+name]["post"]
        assert post["operationId"] == op
        jsonschema.validate(data, post["requestBody"]["content"]["application/json"]["schema"])
    async def run():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app)) as client:
            token = api["Authorization"].split()[1]
            url = "https://localhost:8000"+BASE
            hits = await function_calling.dispatch(client, url, token, "search_knowledge", '{"query":"午睡"}')
            assert hits["nodes"][0]["id"] == "cs-nap"
            for op, text in (("publish","{}"),("search_knowledge",'{"query":"x","scope":"demo"}')):
                with pytest.raises(ValueError):
                    await function_calling.dispatch(client, url, token, op, text)
    asyncio.run(run())


def test_api_human_projection_excludes_profile_and_diagnostics(api):
    dsn = os.environ["KG_TEST_DSN"]
    with psycopg.connect(dsn) as db:
        for name in ("ai_sharing", "ai_relationships"):
            db.execute((ROOT / f"db/{name}.sql").read_text())
        db.execute("""INSERT INTO kg_node(id,label,name,subtype,props)
                      VALUES ('rs-test','Resource','张老师','Human','{"description":"仅园内"}')""")
        db.execute("""SELECT kg_ai_share('live','role',jsonb_build_array(
                      jsonb_build_object('id',id,'revision',revision,'role','讲解员')))
                      FROM kg_ai_status WHERE id='rs-test'""")

    async def run():
        app = kg_mcp.create_app()
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                headers=api, transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            for path, args in [("node", {"node_id": "rs-test"}), ("search", {"query": "讲解员"})]:
                response = await client.post(BASE + path, json=args)
                assert response.status_code == 200
                data = str(response.json())
                assert "讲解员" in data
                assert all(value not in data for value in ("张老师", "仅园内", "checks", "role_options"))
    try:
        asyncio.run(run())
    finally:
        with psycopg.connect(dsn) as db:
            db.execute("DROP TABLE kg_ai_edge_access CASCADE")
            db.execute((ROOT / "db/ai_search.sql").read_text())
