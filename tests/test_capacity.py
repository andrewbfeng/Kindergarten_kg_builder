"""Overload, isolation and recovery with no real service outage."""
import asyncio
import hashlib
import secrets

import httpx
import psycopg
import pytest


def test_trip_single_probe_recovery_and_stale_completion(monkeypatch):
    import service_guard as guard

    now = 100
    monkeypatch.setattr(guard, "monotonic", lambda: now)
    gate = guard.Gate(2)
    with gate.slot():
        for _ in range(3):
            with pytest.raises(psycopg.OperationalError), gate.slot():
                raise psycopg.OperationalError()
    # A late success must not cancel a more recent trip.
    with pytest.raises(guard.Busy):
        with gate.slot():
            pytest.fail("no DB calls during cooldown")
    now += 6
    with gate.slot():
        with pytest.raises(guard.Busy), gate.slot():
            pytest.fail("only one recovery probe")
    with gate.slot(), gate.slot():
        with pytest.raises(guard.Busy), gate.slot():
            pytest.fail("capacity exceeded")


def test_web_graph_outage_trips_per_scope_and_keeps_home_available(monkeypatch):
    import webapp
    from werkzeug.security import generate_password_hash
    monkeypatch.setenv("KG_WEB_SECRET", secrets.token_hex())
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("test"))
    monkeypatch.setenv("KG_ACCESS_HASHES", '{"DEMO":"unused"}')
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=demo")
    app = webapp.create_app()
    client = app.test_client()
    assert client.post("/login", data={"password": "test"}).status_code == 303
    attempted = []

    def failed(dsn, **options):
        attempted.append(options)
        raise psycopg.OperationalError("private-details")

    monkeypatch.setattr(psycopg, "connect", failed)
    for _ in range(5):
        response = client.get("/api/graph")
        assert response.status_code == 503 and int(response.headers["Retry-After"]) > 0
        assert b"private-details" not in response.data
    assert len(attempted) == 3 and attempted[0]["connect_timeout"] <= 3
    assert client.get("/").status_code == 200
    with client.session_transaction() as s:
        s.update(account="DEMO", stamp=hashlib.sha256(b"unused").hexdigest())
    assert client.get("/api/graph").status_code == 503
    assert len(attempted) == 4


def test_mcp_rejects_burst_before_auth_db_and_recovers(monkeypatch, caplog):
    import kg_mcp
    caplog.set_level("INFO", logger="kg_mcp")
    monkeypatch.setenv("KG_MCP_MAX_INFLIGHT", "2")
    monkeypatch.setenv("KG_MCP_DSN", "dbname=mock")
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)

    async def run():
        held = asyncio.Event()
        attempts = []

        async def slow(*args):
            attempts.append(1)
            await held.wait()
            return None

        monkeypatch.setattr(kg_mcp, "token_account", slow)
        app = kg_mcp.create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost",
                                     headers={"Authorization": "Bearer kg_" + secrets.token_urlsafe(32)}) as http:
            calls = [asyncio.create_task(http.post("/mcp")) for _ in range(12)]
            await asyncio.sleep(0.05)
            held.set()
            replies = await asyncio.gather(*calls)
            assert len(attempts) == 2
            assert caplog.text.count("operation=reject result=capacity") == 10
            assert sum(r.status_code == 503 and r.headers.get("Retry-After") == "1" for r in replies) == 10
            assert (await http.post("/mcp")).status_code == 401
            assert len(attempts) == 3

    asyncio.run(run())


def test_dashboard_only_reports_aggregates_and_separates_proxy_statuses():
    from mcp_report import dashboard
    audit = ["time=123 account=T02 client=client-secret operation=save_draft result=error",
             "time=124 account=- client=- operation=reject result=cooldown",
             "time=125 account=T02 client=xx operation=tools/list result=ok",
             "time=126 account=T02 client=xx operation=api.get_node result=404",
             "time=127 account=T02 client=xx operation=validate_draft result=invalid",
             "time=128 account=T02 client=xx operation=<secret> result=ok",
             "ignored private-text"]
    nginx = ['1.2.3.4 - - [timestamp] "POST /mcp-live HTTP/1.1" 503 1',
             '1.2.3.4 - - [timestamp] "POST /mcp HTTP/1.1" 401 1',
             '1.2.3.4 - - [timestamp] "POST /api-live/v1/knowledge/search HTTP/2.0" 200 1']
    html = dashboard(audit, nginx, "live")
    assert all(x in html for x in ["save_draft", "tools/list", "503", "404", "validate_draft", "冷却"])
    assert "401" not in html
    for secret in ["T02", "private-text", "secret", "1.2.3.4", "account=", "client="]:
        assert secret not in html
    assert "没有可用记录" in dashboard([], [], "demo")


def test_proxy_bounds_requests_before_gunicorn():
    from conftest import ROOT
    for name in ("deploy/kg-web.nginx", "deploy/demo/site.nginx"):
        config = (ROOT / name).read_text()
        assert "limit_conn_zone $server_name zone=kg_web:" in config
        protected = config.split("location / {")[-1]
        assert "limit_conn kg_web " in protected
        assert "proxy_read_timeout" in protected and "proxy_connect_timeout" in protected
