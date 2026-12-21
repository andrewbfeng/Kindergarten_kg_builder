"""School AI integration, using the MCP SDK and a disposable graph."""
import argparse
import asyncio
import hashlib
import os
import secrets

import httpx
import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from conftest import SAMPLE_PATH, kg, share, share_sample


@pytest.fixture
def graph(monkeypatch):
    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("set KG_TEST_DSN to a disposable database")
    monkeypatch.setattr(kg, "DSN", dsn)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    with kg.connect() as conn:
        share_sample(conn)
    return dsn


def call(dsn, tool, **args):
    import kg_mcp

    async def run():
        async with create_connected_server_and_client_session(kg_mcp.create_server(dsn)) as client:
            return await client.call_tool(tool, args)

    return asyncio.run(run())


def test_repeated_http_tools_reuse_async_connections(cloud, monkeypatch):
    import psycopg
    import ssl

    connections = []
    connect = psycopg.AsyncConnection.connect

    async def tracking(*args, **kwargs):
        conn = await connect(*args, **kwargs)
        connections.append(conn)
        return conn

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", tracking)
    def blocking(*args, **kwargs):
        raise AssertionError("blocking SQL")

    monkeypatch.setattr(psycopg, "connect", blocking)

    async def run():
        async with httpx.AsyncClient(verify=ssl.create_default_context(cafile=cloud["SSL_CERT_FILE"]),
                                     headers={"Authorization": "Bearer " + cloud["KG_MCP_TOKEN"],
                                              "Accept": "application/json, text/event-stream"}) as http:
            for i in range(5):
                reply = await http.post(cloud["KG_MCP_URL"], json={
                    "jsonrpc": "2.0", "id": i, "method": "tools/call",
                    "params": {"name": "get_node", "arguments": {"node_id": "cs-nap"}}})
                assert reply.json()["result"]["structuredContent"]["id"] == "cs-nap"
        assert len(connections) <= 2

    asyncio.run(run())


def test_keyword_search_by_name_and_teaching_content(graph):
    result = call(graph, "search_nodes", query=" 午睡 ", label="Case", limit=1)
    assert not result.isError, result.content
    assert result.structuredContent["nodes"] == [{
        "id": "cs-nap", "name": "午睡前的“渐暗”过渡", "label": "Case", "subtype": "ChildGrowthTheme",
    }]
    assert "cs-nap" in [n["id"] for n in call(graph, "search_nodes", query="平稳入睡").structuredContent["nodes"]]
    for query in ("%", "_", "' OR true --", "李老师"):
        assert call(graph, "search_nodes", query=query).structuredContent == {"nodes": []}


def test_detail_excludes_media_and_staff_fields(graph):
    import psycopg
    from psycopg.types.json import Jsonb

    props = dict(name="散步", question="风从哪里来？", photos=["s3://private/photo"],
                 dialogue="private conversation", internal="private notes")
    with psycopg.connect(graph) as conn:
        conn.execute("INSERT INTO kg_node (id,label,name,props) VALUES ('a','Activity','散步',%s)",
                     (Jsonb(props),))
        share(conn, "a")
    result = call(graph, "get_node", node_id="a")
    assert not result.isError, result.content
    assert result.structuredContent == {"id": "a", "label": "Activity", "name": "散步",
                                        "subtype": None, "props": {"question": "风从哪里来？"}}
    assert call(graph, "search_nodes", query="private").structuredContent == {"nodes": []}
    case = call(graph, "get_node", node_id="cs-nap").structuredContent
    assert "teacher" not in case["props"] and "平稳入睡" in case["props"]["purpose"]
    assert call(graph, "get_node", node_id="unknown").isError


def test_related_nodes_preserve_edge_type_and_direction(graph):
    out = call(graph, "related_nodes", node_id="cs-nap", relation="USES_RESOURCE")
    assert not out.isError, out.content
    edges = out.structuredContent["edges"]
    assert [e["dst"] for e in edges] == ["rs-music", "rs-nap-room"]
    assert all(e["src"] == "cs-nap" and e["type"] == "USES_RESOURCE" for e in edges)
    incoming = call(graph, "related_nodes", node_id="rs-nap-room").structuredContent
    assert any(e["src"] == "cs-nap" and "渐暗" in e["src_name"] for e in incoming["edges"])
    assert len(call(graph, "related_nodes", node_id="cs-nap", limit=2).structuredContent["edges"]) == 2


@pytest.mark.parametrize("tool,args", [
    ("search_nodes", {"query": "   "}), ("search_nodes", {"query": "a" * 201}),
    ("search_nodes", {"query": "午睡", "limit": 21}),
    ("related_nodes", {"node_id": "cs-nap", "limit": 0}),
    ("related_nodes", {"node_id": ""}),
])
def test_tool_inputs_are_bounded(graph, tool, args):
    assert call(graph, tool, **args).isError


def test_database_failure_does_not_disclose_connection_details(monkeypatch):
    import psycopg

    def unavailable(*args, **kwargs):
        raise psycopg.OperationalError("database-private-host")

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", unavailable)
    result = call("dbname=only_this", "get_node", node_id="cs-nap")
    assert result.isError and "database-private-host" not in str(result.content)
    assert "知识库暂时不可用" in str(result.content)


@pytest.mark.parametrize("dsn,token", [("", "x" * 43), ("dbname=kg", ""), ("dbname=kg", "short")])
def test_no_default_database_or_anonymous_http(monkeypatch, dsn, token):
    import kg_mcp
    monkeypatch.setenv("KG_DSN", "dbname=live")
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=demo")
    monkeypatch.setenv("KG_MCP_DSN", dsn)
    monkeypatch.setenv("KG_MCP_TOKEN", token)
    with pytest.raises(ValueError, match="KG_MCP_"):
        kg_mcp.create_app()


def test_http_authenticates_before_processing_mcp(monkeypatch):
    import kg_mcp

    token = "kg_" + secrets.token_urlsafe(32)

    async def lookup(dsn, digest):
        return "T01" if digest == hashlib.sha256(token.encode()).hexdigest() else None

    monkeypatch.setattr(kg_mcp, "token_account", lookup)
    monkeypatch.setenv("KG_MCP_DSN", "dbname=unused")
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)
    app = kg_mcp.create_app()

    async def run():
        transport = httpx.ASGITransport(app=app)
        async with app.router.lifespan_context(app), httpx.AsyncClient(
            transport=transport, base_url="http://127.0.0.1:8000"
        ) as client:
            for method in ("GET", "POST", "DELETE"):
                for auth in ("", "Bearer wrong", "Basic " + token):
                    reply = await client.request(method, "/mcp", headers={"Authorization": auth})
                    assert reply.status_code == 401 and reply.headers["www-authenticate"] == "Bearer"
            auth = {"Authorization": "Bearer " + token, "Accept": "application/json, text/event-stream"}
            req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            bad = await client.post("/mcp", json=req, headers={**auth, "Origin": "https://other.invalid"})
            assert bad.status_code == 403
            good = await client.post("/mcp", json=req, headers=auth)
            assert good.status_code == 200
            tools = good.json()["result"]["tools"]
            assert {t["name"] for t in tools} == {"search_nodes", "get_node", "related_nodes"}
            assert all(t["annotations"]["readOnlyHint"] for t in tools)

    asyncio.run(run())


@pytest.fixture
def cloud(graph, tmp_path, monkeypatch, request):
    """Run the real HTTP adapter with a temporary, trusted loopback certificate."""
    if getattr(request, "param", None) == "api":
        monkeypatch.setenv("KG_AGENT_API", "live")
        monkeypatch.setenv("KG_AI_SEARCH", "live")
    import socket
    import subprocess
    import threading
    import time

    import uvicorn
    import kg_mcp

    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], capture_output=True, check=True)
    import psycopg
    from werkzeug.security import generate_password_hash
    import webapp

    with psycopg.connect(graph) as conn:
        conn.execute((kg.ROOT / "db/mcp_tokens.sql").read_text())
        conn.execute("TRUNCATE kg_mcp_token")
    monkeypatch.setenv("KG_WEB_SECRET", secrets.token_hex())
    monkeypatch.setenv("KG_TEACHER_HASH", generate_password_hash("owner-test"))
    monkeypatch.setenv("KG_MCP_SCOPE", "live")
    monkeypatch.delenv("KG_MCP_TOKEN", raising=False)
    teacher = webapp.create_app().test_client()
    assert teacher.post("/login", data={"password": "owner-test"}).status_code == 303
    token = teacher.post("/api/mcp-token", headers={"X-KG-Account": "OWNER"}).json["token"]
    monkeypatch.setenv("KG_MCP_DSN", graph)
    monkeypatch.setenv("KG_DSN", "dbname=wrong")
    monkeypatch.setenv("KG_DEMO_DSN", "dbname=wrong")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"https://127.0.0.1:{sock.getsockname()[1]}/mcp"
        server = uvicorn.Server(uvicorn.Config(kg_mcp.create_app(), ssl_certfile=str(cert),
                                                ssl_keyfile=str(key), ws="none", log_level="error"))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield {"KG_MCP_URL": url, "KG_MCP_TOKEN": token, "SSL_CERT_FILE": str(cert)}
        finally:
            server.should_exit = True
            worker.join(5)


async def check_tools(streams):
    from mcp import ClientSession

    async with ClientSession(*streams[:2]) as client:
        await client.initialize()
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == {"search_nodes", "get_node", "related_nodes"}
        assert all(t.annotations.readOnlyHint for t in tools)
        hits = await client.call_tool("search_nodes", {"query": "午睡", "label": "Case"})
        node_id = hits.structuredContent["nodes"][0]["id"]
        node = await client.call_tool("get_node", {"node_id": node_id})
        assert "平稳入睡" in node.structuredContent["props"]["purpose"]
        links = await client.call_tool("related_nodes", {"node_id": node_id, "relation": "USES_RESOURCE"})
        assert len(links.structuredContent["edges"]) == 2
        assert (await client.call_tool("get_node", {"node_id": "unknown"})).isError


@pytest.mark.parametrize("transport", ["http", "stdio"])
def test_both_transports_reach_the_cloud_graph(cloud, transport):
    import ssl
    import sys

    from mcp import StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client

    async def run():
        if transport == "http":
            headers = {"Authorization": "Bearer " + cloud["KG_MCP_TOKEN"]}
            context = ssl.create_default_context(cafile=cloud["SSL_CERT_FILE"])
            async with httpx.AsyncClient(headers=headers, verify=context) as http:
                async with streamable_http_client(cloud["KG_MCP_URL"], http_client=http) as streams:
                    await check_tools(streams)
        else:
            params = StdioServerParameters(command=sys.executable,
                                           args=[str(kg.ROOT / "scripts/kg_mcp_stdio.py")], env=cloud)
            async with stdio_client(params) as streams:
                await check_tools(streams)

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize("url", [
    "http://school.invalid/mcp", "https://name:secret@school.invalid/mcp",
    "https://school.invalid/mcp?token=secret", "", "https:///mcp",
])
def test_stdio_requires_a_clean_https_endpoint(monkeypatch, url):
    import kg_mcp_stdio

    monkeypatch.setenv("KG_MCP_URL", url)
    monkeypatch.setenv("KG_MCP_TOKEN", "x" * 43)
    monkeypatch.setattr(kg_mcp_stdio.httpx, "AsyncClient", lambda **kw: pytest.fail("unsafe connection"))
    with pytest.raises(ValueError, match="KG_MCP_URL"):
        asyncio.run(kg_mcp_stdio.main())


@pytest.mark.parametrize("query", ["午睡", "找不到的案例"])
def test_agent_example_queries_cloud_without_a_database_or_model(cloud, query, tmp_path):
    import json
    import subprocess
    import sys

    env = {**os.environ, **cloud}
    for key in ("KG_DSN", "KG_DEMO_DSN", "KG_MCP_DSN"):
        env.pop(key, None)
    result = subprocess.run([sys.executable, str(kg.ROOT / "scripts/kg_mcp_example.py"), query],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stderr
    assert cloud["KG_MCP_TOKEN"] not in result.stdout + result.stderr
    answer = json.loads(result.stdout)
    if query == "午睡":
        assert answer["case"]["id"] == "cs-nap"
        assert "平稳入睡" in answer["case"]["props"]["purpose"]
        assert {edge["dst"] for edge in answer["resources"]} == {"rs-music", "rs-nap-room"}
    else:
        assert answer == {"case": None, "resources": []}


def test_agent_example_reports_rejected_token_without_disclosing_it(cloud):
    import subprocess
    import sys

    invalid = "kg_" + secrets.token_urlsafe(32)
    result = subprocess.run([sys.executable, str(kg.ROOT / "scripts/kg_mcp_example.py")],
                            env={**os.environ, **cloud, "KG_MCP_TOKEN": invalid},
                            capture_output=True, text=True, timeout=25)
    assert result.returncode != 0 and not result.stdout
    assert invalid not in result.stderr
    assert "KG_MCP_TOKEN" in result.stderr and "Traceback" not in result.stderr


def test_direct_knowledge_reads_match_mcp_and_exclude_private_fields(graph):
    from knowledge import KnowledgeService

    service = KnowledgeService(graph)
    for tool, args in [
        ("search_nodes", dict(query=" 午睡 ", label="Case", limit=1)),
        ("get_node", dict(node_id=" cs-nap ")),
        ("related_nodes", dict(node_id="cs-nap", relation="USES_RESOURCE", limit=1)),
    ]:
        direct = asyncio.run(getattr(service, tool)(**args))
        assert direct == call(graph, tool, **args).structuredContent
    assert "teacher" not in asyncio.run(service.get_node("cs-nap"))["props"]
    assert asyncio.run(service.search_nodes("李老师")) == {"nodes": []}


def test_direct_knowledge_reads_validate_before_connecting(monkeypatch):
    import psycopg
    from knowledge import KnowledgeService

    def unexpected(*args, **kwargs):
        pytest.fail("invalid request reached the database")

    monkeypatch.setattr(psycopg.AsyncConnection, "connect", unexpected)
    monkeypatch.setenv("PGDATABASE", "implicit")
    for dsn in ("", "host=localhost"):
        with pytest.raises(ValueError):
            KnowledgeService(dsn)
    service = KnowledgeService("dbname=unused")
    for method, args in [
        (service.search_nodes, dict(query=" ")),
        (service.search_nodes, dict(query="午睡", limit=21)),
        (service.get_node, dict(node_id="x" * 201)),
        (service.related_nodes, dict(node_id="cs-nap", limit=0)),
    ]:
        with pytest.raises(ValueError):
            asyncio.run(method(**args))


def test_stdio_bridge_can_discover_and_submit_revisions_over_https(graph, monkeypatch, request):
    import sys
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with kg.connect() as conn:
        conn.execute((kg.ROOT / "db/mcp_drafts.sql").read_text())
        conn.execute((kg.ROOT / "db/mcp_revisions.sql").read_text())
        conn.execute("TRUNCATE kg_mcp_draft")
    monkeypatch.setenv("KG_MCP_DRAFTS", "live")
    monkeypatch.setenv("KG_MCP_REVISIONS", "live")
    cloud = request.getfixturevalue("cloud")

    async def run():
        params = StdioServerParameters(command=sys.executable,
                                       args=[str(kg.ROOT / "scripts/kg_mcp_stdio.py")], env=cloud)
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            schema = await client.call_tool("get_ontology", {"label": "Case"})
            assert "purpose" in schema.structuredContent["labels"]["Case"]["revision_fields"]
            info = (await client.call_tool("check_connection", {})).structuredContent
            assert info["scope"] == "live" and info["summary_only"]
            preview = await client.call_tool("validate_draft", {
                "draft_id": "dry", "nodes": [schema.structuredContent["activity_example"]], "edges": []})
            assert preview.structuredContent["valid"]
            assert (await client.call_tool("list_drafts", {"summary_only": True})).structuredContent["drafts"] == []
            node = await client.call_tool("get_node", {"node_id": "cs-nap"})
            result = await client.call_tool("propose_revision", {"draft_id": "nap-update", "updates": [
                {"id": "cs-nap", "base_version": node.structuredContent["base_version"],
                 "props": {"purpose": "帮助幼儿建立午休习惯"}}]})
            assert result.structuredContent["status"] == "pending"
            [summary] = (await client.call_tool("list_drafts", {"summary_only": True})).structuredContent["drafts"]
            assert summary["revision_targets"] == ["cs-nap"] and "graph" not in summary
            assert (await client.call_tool("get_node", {"node_id": "cs-nap"})).structuredContent == node.structuredContent

    asyncio.run(asyncio.wait_for(run(), 20))


@pytest.mark.parametrize("cloud", ["api"], indirect=True)
def test_python_sdk_and_cli_use_real_tls_and_same_contract(cloud, monkeypatch):
    import subprocess
    import sys
    from conftest import ROOT
    monkeypatch.syspath_prepend(str(ROOT / "sdk"))
    from kg_agent import Client, APIError
    monkeypatch.setenv("SSL_CERT_FILE", cloud["SSL_CERT_FILE"])
    monkeypatch.setenv("KG_API_TOKEN", cloud["KG_MCP_TOKEN"])
    monkeypatch.setenv("KG_API_URL", cloud["KG_MCP_URL"].removesuffix("/mcp")+"/api/v1/knowledge/")
    with Client() as client:
        assert client.search("午睡", label="Case")["nodes"][0]["id"] == "cs-nap"
        assert client.node("cs-nap")["name"].startswith("午睡")
        edges = client.related("cs-nap", page_size=1)["edges"]
        assert len(edges) >= 2 and edges == client.related("cs-nap")["edges"]
        assert client.context("午睡")["cases"][0]["source"].startswith("/#kg=live")
        with pytest.raises(APIError) as hidden:
            client.node("missing")
        assert hidden.value.code == 4

    def cli(*args):
        return subprocess.run([sys.executable, "-m", "kg_agent", *args], cwd=ROOT/"sdk",
                              capture_output=True, text=True, timeout=25)
    import json
    result = cli("context", "午睡")
    assert result.returncode == 0 and json.loads(result.stdout)["cases"][0]["id"] == "cs-nap"
    bad = "kg_" + secrets.token_urlsafe(32)
    monkeypatch.setenv("KG_API_TOKEN", bad)
    result = cli("node", "cs-nap")
    assert result.returncode == 3 and not result.stdout and bad not in result.stderr
    assert cli("publish", "x").returncode == 2
