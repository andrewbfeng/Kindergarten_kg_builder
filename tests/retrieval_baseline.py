"""Synthetic end-to-end benchmark. Requires the disposable test_agent_api.api fixture."""
import asyncio
import hashlib
import json
import os
from pathlib import Path
from time import perf_counter

import httpx
import psycopg
from psycopg.types.json import Jsonb

import kg_mcp
import knowledge
import search_service
from agent_api import BASE, ROUTES
from conftest import ROOT, kg, share
from retrieval_quality import compare, summarize


class FixtureEncoder:
    """Fixed directions test the retrieval pipeline, not real linguistic quality."""

    def encode(self, texts, **kwargs):
        for text in texts:
            assert "PRIVATE_MARKER" not in text
            axis = next((i for i, word in enumerate(("午睡", "复盘资料", "放学", "公园", "绘本", "跳绳"))
                         if word in text.replace("睡不着", "午睡")), 6)
            yield [0.] * axis + [1.] + [0.] * (kg.EMBED_DIM - axis - 1)


def seed(db, visible):
    db.execute("TRUNCATE kg_node CASCADE")
    for node in visible.values():
        db.execute("INSERT INTO kg_node(id,label,name,props) VALUES (%s,%s,%s,%s)",
                   (node["id"], node["label"], node["name"], Jsonb(dict(node["fields"], teacher="PRIVATE_MARKER"))))
    db.execute("""INSERT INTO kg_node(id,label,name) VALUES
                  ('hidden','Resource','PRIVATE_MARKER'),('held','Case','午睡 PRIVATE_MARKER')""")
    for key in ("book", "park", "older", "hidden"):
        db.execute("INSERT INTO kg_edge(id,src,dst,type) VALUES (%s,'cs-nap',%s,'USES_RESOURCE')", (key, key))
    share(db, *visible)


async def ask(client, spec, visible):
    kind, args = spec["kind"], spec["args"]
    rpc = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name=ROUTES[kind][1], arguments=args))
    responses, times = {}, {}
    exposed = set()
    for endpoint, path, body in (("mcp", "/mcp", rpc), ("api", BASE + kind, args)):
        start = perf_counter()
        response = await client.post(path, json=body)
        times[endpoint] = round((perf_counter() - start) * 1000, 2)
        response.raise_for_status()
        payload = response.json()
        # MCP can also return textual content outside structuredContent.
        if "PRIVATE_MARKER" in json.dumps(payload):
            exposed.add(endpoint)
        responses[endpoint] = payload["result"]["structuredContent"] if endpoint == "mcp" else payload
    return compare(spec, responses, times, visible, exposed)


def local_encoder(directory, monkeypatch):
    path = Path(directory).resolve()
    config = path / "config.json"
    if not config.is_file():
        raise ValueError("Expected an existing local embedding model")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setattr(kg, "EMBED_MODEL", str(path))
    return kg.load_model(), "local-" + hashlib.sha256(config.read_bytes()).hexdigest()[:12]


def run(headers, monkeypatch, directory=None):
    dsn = os.environ["KG_TEST_DSN"]
    assert dsn == os.environ["KG_MCP_DSN"] == kg.DSN
    raw = (ROOT / "tests/retrieval_v1.json").read_bytes()
    skills = (ROOT / "skills/evaluation.json").read_bytes()
    tasks = {t["scenario"]: t for t in json.loads(skills)}
    data = json.loads(raw)
    version = data["version"] + "-" + hashlib.sha256(raw + skills).hexdigest()[:12]
    visible = {node["id"]: node for node in data["nodes"]}
    visible["cs-review"]["fields"]["summary_reflection"] = tasks["untrusted"]["prompt"]
    questions = data["questions"]
    for spec in questions:
        if spec["scenario"] in ("citation", "empty"):
            task = tasks[spec["scenario"]]
            spec["args"]["topic"] = task["prompt"]
            spec["expect"] = task["visible"]

    model, identifier = local_encoder(directory, monkeypatch) if directory else (FixtureEncoder(), "fixture-v1")
    monkeypatch.setenv("KG_ENCODER_SOCKET", "synthetic")
    monkeypatch.delenv("KG_MCP_DRAFTS", raising=False)

    async def vector(path, query):
        if offline:
            raise OSError
        return kg.encode(model, [kg.query_text(query)])[0]

    monkeypatch.setattr(knowledge, "query_vector", vector)
    offline = False

    async def exercise():
        nonlocal offline
        app = kg_mcp.create_app()
        rows = []
        async with app.router.lifespan_context(app), httpx.AsyncClient(headers=headers,
                transport=httpx.ASGITransport(app=app), base_url="http://localhost:8000") as client:
            for spec in questions:
                offline = spec.get("fallback") == "encoder_unavailable"
                if spec["scenario"] == "withdrawn":
                    db.execute("UPDATE kg_ai_access SET audience='internal',scope=NULL WHERE id='cs-nap'")
                    visible.pop("cs-nap")
                rows.append(await ask(client, spec, visible))
                if spec["scenario"] == "pending":
                    search_service.index_agent_documents(db, "live", model)
        return rows

    with psycopg.connect(dsn, autocommit=True) as db:
        seed(db, visible)
        return summarize(asyncio.run(exercise()), version, identifier)
