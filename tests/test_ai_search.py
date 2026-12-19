"""The opt-in Agent index must never reuse a website vector or private text."""
import asyncio
import os
import socketserver
import threading

import psycopg
from psycopg.types.json import Jsonb
import pytest

from conftest import ROOT, kg

MIGRATION = ROOT / "db/ai_search.sql"


@pytest.fixture
def graph(monkeypatch):
    dsn = os.getenv("KG_TEST_DSN")
    if not dsn:
        pytest.skip("needs disposable PostgreSQL")
    monkeypatch.setattr(kg, "DSN", dsn)
    kg.cmd_init(None)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node, kg_ai_vector, kg_ai_scope, kg_ai_withheld")
        conn.execute("INSERT INTO kg_ai_scope(scope) VALUES ('live')")
        yield conn


def add(conn, key, name, label="Case", **props):
    conn.execute("""INSERT INTO kg_node(id, label, name, props, content)
                    VALUES (%s,%s,%s,%s,'private website text')""",
                 (key, label, name, Jsonb(dict(name=name, **props))))


def test_shareable_projection_precedes_indexing(graph):
    add(graph, "safe", "入园适应", purpose="缓解分离焦虑", age_group=["小班"],
        teacher="王老师", notes="private", photos=["s3://private"])
    add(graph, "bad-name", "赵老师的记录")
    add(graph, "bad-text", "手工", purpose="家长电话 １３８ ００００ ００００")
    add(graph, "bad-email", "绘画", purpose="联系 test@example.org")
    add(graph, "bad-list", "教材", "Resource", tags=["教材", "微信号 abc"])
    add(graph, "bad-shape", "游戏", purpose={"private": "hidden"})
    add(graph, "bad-url", "故事", purpose="https://example.org/private")
    add(graph, "withheld", "撤回")
    graph.execute("INSERT INTO kg_ai_withheld VALUES ('withheld')")
    [(key, body)] = graph.execute("SELECT id,body FROM kg_ai_source").fetchall()
    assert key == "safe"
    assert all(t in body for t in ["入园适应", "缓解分离焦虑", "小班"])
    assert "private" not in body and "王老师" not in body
    graph.execute("UPDATE kg_node SET props=props || '{\"teacher\":\"李老师\"}'")
    assert graph.execute("SELECT body FROM kg_ai_source").fetchall() == [(body,)]


def test_freshness_and_withdrawal_at_read_time(graph):
    add(graph, "case", "游戏", purpose="合作")
    graph.execute("""INSERT INTO kg_ai_vector
                     SELECT id,fingerprint,array_fill(1.0, ARRAY[1024])::vector FROM kg_ai_source""")

    def current():
        return graph.execute("SELECT id,embedding IS NOT NULL FROM kg_ai_current").fetchall()

    assert current() == [("case", True)]
    graph.execute("UPDATE kg_node SET props=props || '{\"teacher\":\"王老师\"}'")
    assert current() == [("case", True)]
    graph.execute("UPDATE kg_node SET props=props || '{\"purpose\":\"交流\"}'")
    assert current() == [("case", False)]
    graph.execute("INSERT INTO kg_ai_withheld VALUES ('case')")
    assert current() == []
    graph.execute("DELETE FROM kg_ai_withheld")
    graph.execute("DELETE FROM kg_node")
    assert current() == []


def test_indexer_uses_only_safe_text_and_rechecks_after_inference(graph, monkeypatch):
    import search_service
    from test_embed import StubModel

    add(graph, "nap", "午睡", teacher="王老师", purpose="休息")
    add(graph, "blocked", "姓名：张三")
    monkeypatch.setenv("KG_SEARCH", "live")
    monkeypatch.setenv("KG_AI_SEARCH", "live")
    # Website vectors are already present. They must not be copied or overwritten.
    graph.execute("UPDATE kg_node SET embedding=array_fill(1.0, ARRAY[1024])::vector")
    model = StubModel()
    search_service.index_pending(model)
    assert model.calls == [["午睡\n休息"]]
    search_service.index_pending(model)
    assert len(model.calls) == 1
    assert graph.execute("SELECT id FROM kg_ai_current WHERE embedding IS NOT NULL").fetchall() == [("nap",)]

    class EditingModel(StubModel):
        def encode(self, texts, **kwargs):
            graph.execute("UPDATE kg_node SET name='最新标题' WHERE id='nap'")
            return super().encode(texts, **kwargs)

    graph.execute("UPDATE kg_node SET name='旧标题' WHERE id='nap'")
    search_service.index_pending(EditingModel())
    assert not graph.execute("""SELECT 1 FROM kg_ai_vector v JOIN kg_ai_source s USING(id)
                                WHERE v.fingerprint <> s.fingerprint""").fetchall()
    search_service.index_pending(model)
    assert graph.execute("SELECT name FROM kg_ai_current WHERE embedding IS NOT NULL").fetchall() == [("最新标题",)]
    graph.execute("DELETE FROM kg_node")
    search_service.index_pending(model)
    assert graph.execute("SELECT count(*) FROM kg_ai_vector").fetchone() == (0,)


def test_index_scope_is_pinned_and_opt_in(graph, monkeypatch):
    import search_service
    from test_embed import StubModel

    add(graph, "one", "午睡")
    graph.execute("UPDATE kg_node SET embedding=array_fill(1.0, ARRAY[1024])::vector")
    monkeypatch.setenv("KG_SEARCH", "live")
    model = StubModel()
    for switch in ("", "all", "demo"):
        monkeypatch.setenv("KG_AI_SEARCH", switch)
        search_service.index_pending(model)
    monkeypatch.setenv("KG_AI_SEARCH", "live")
    graph.execute("UPDATE kg_ai_scope SET scope='demo'")
    search_service.index_pending(model)
    assert not model.calls


@pytest.fixture
def encoder(tmp_path, monkeypatch):
    from test_embed import StubModel
    monkeypatch.syspath_prepend(str(ROOT / "deploy/demo"))
    import isolated

    class TeachingModel(StubModel):
        def encode(self, texts, **kwargs):
            return super().encode([t.replace("睡不着", "午睡") for t in texts], **kwargs)

    path = str(tmp_path / "encoder.sock")
    with socketserver.UnixStreamServer(path, isolated.Encode) as server:
        server.model = TeachingModel()
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield path, server.model
        finally:
            server.shutdown()
            worker.join(2)


def test_hybrid_search_uses_public_vectors_and_deterministic_order(graph, encoder):
    import search_service
    from knowledge import KnowledgeService

    path, model = encoder
    add(graph, "b", "午睡准备", teacher="private")
    add(graph, "a", "午睡灯光", "Resource")
    add(graph, "z", "午睡")
    add(graph, "d", "洗手")
    add(graph, "p", "午睡", purpose="电话 13800000000")
    search_service.index_agent_documents(graph, "live", model)
    service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket=path)

    def search(q, **kwargs):
        return asyncio.run(service.search_knowledge(q, **kwargs))

    result = search("孩子睡不着")
    assert result["mode"] == "hybrid"
    assert [r["id"] for r in result["nodes"]] == ["a", "b", "z"]
    assert all(r["match"] == "semantic" for r in result["nodes"])
    assert "private" not in str(result)
    assert model.calls[-1] == [kg.query_text("孩子午睡")]
    hits = search("午睡", label="Case", limit=2)["nodes"]
    assert [n["id"] for n in hits] == ["z", "b"]
    assert all(n["match"] == "both" for n in hits)
    assert search("孩子睡不着", label="Activity")["nodes"] == []
    assert search("午睡", limit=1)["nodes"] == hits[:1]
    assert search("午睡", label="Case")["nodes"] == hits
    with pytest.raises(ValueError):
        search("午睡", limit=21)


def test_keyword_fallback_uses_same_projection_even_without_an_index(graph):
    from knowledge import KnowledgeService

    add(graph, "ok", "午睡", teacher="private")
    add(graph, "blocked", "午睡", purpose="微信号 private")
    service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket="/no-such.sock")
    result = asyncio.run(service.search_knowledge("午睡"))
    assert result["mode"] == "keyword" and result["fallback"] == "encoder_unavailable"
    assert [r["id"] for r in result["nodes"]] == ["ok"]
    for q in ("private", "%", "不存在"):
        assert asyncio.run(service.search_knowledge(q))["nodes"] == []
    for scope in ("demo", None):
        with pytest.raises(PermissionError):
            asyncio.run(KnowledgeService(kg.DSN, search_scope=scope).search_knowledge("午睡"))


@pytest.mark.parametrize("reply", [b"[]\n", b"x" * 70000 + b"\n", b"[[1,2]]\n"])
def test_invalid_encoder_reply_falls_back(graph, tmp_path, reply):
    from knowledge import KnowledgeService

    add(graph, "one", "午睡")
    path = str(tmp_path / "bad.sock")

    async def broken(reader, writer):
        await reader.readline()
        writer.write(reply)
        writer.close()

    async def run():
        async with await asyncio.start_unix_server(broken, path):
            service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket=path)
            result = await service.search_knowledge("午睡")
            assert result["mode"] == "keyword" and result["nodes"][0]["id"] == "one"

    asyncio.run(run())


def test_slow_encoder_cannot_block_other_searches_or_leak_inputs(graph, tmp_path):
    from knowledge import KnowledgeService

    add(graph, "one", "午睡")
    add(graph, "two", "午睡", purpose="联系方式 123")
    path = str(tmp_path / "slow.sock")

    async def run():
        started = asyncio.Event()

        async def delayed(reader, writer):
            await reader.readline()
            started.set()
            await reader.read()
            writer.close()

        async with await asyncio.start_unix_server(delayed, path):
            service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket=path)
            first = asyncio.create_task(service.search_knowledge("午睡"))
            await asyncio.wait_for(started.wait(), timeout=1)
            second = await asyncio.wait_for(service.search_knowledge("午睡"), timeout=1)
            assert second["mode"] == "keyword" and not first.done()
            assert [row["id"] for row in second["nodes"]] == ["one"]
            assert (await asyncio.wait_for(first, timeout=4))["mode"] == "keyword"

    asyncio.run(run())


def test_no_embeddings_reports_keyword_mode(graph, encoder):
    from knowledge import KnowledgeService

    add(graph, "one", "午睡")
    service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket=encoder[0])
    result = asyncio.run(service.search_knowledge("午睡"))
    assert result["mode"] == "keyword" and result["fallback"] == "index_pending"
    assert [hit["id"] for hit in result["nodes"]] == ["one"]


def test_filter_handles_names_and_obfuscated_contact_details(graph):
    add(graph, "public", "环境是第三位老师", "Philosophy")
    add(graph, "staff", "联系张老师")
    add(graph, "child", "王小明小朋友的记录")
    add(graph, "parent", "张 妈妈 的记录")
    add(graph, "phone", "138\u200b0000 0000")
    add(graph, "address", "入园", purpose="家庭住址：城市路")
    add(graph, "contact", "入园", purpose="联系人：张三")
    assert graph.execute("SELECT id FROM kg_ai_source").fetchall() == [("public",)]


def test_two_actual_databases_never_cross_read(graph, monkeypatch, encoder):
    from knowledge import KnowledgeService
    import search_service

    demo = os.getenv("KG_TEST_DEMO_DSN")
    if not demo:
        pytest.skip("needs a second disposable database")
    live = kg.DSN
    assert demo != live
    path, model = encoder
    add(graph, "school", "午睡")
    search_service.index_agent_documents(graph, "live", model)
    with monkeypatch.context() as patch:
        patch.setattr(kg, "DSN", demo)
        kg.cmd_init(None)
    with psycopg.connect(demo, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node, kg_ai_vector, kg_ai_scope, kg_ai_withheld")
        conn.execute("INSERT INTO kg_ai_scope(scope) VALUES ('demo')")
        add(conn, "demo", "午睡")
        search_service.index_agent_documents(conn, "demo", model)
        with pytest.raises(ValueError, match="scope"):
            search_service.index_agent_documents(conn, "live", model)
    for dsn, scope, expected in [(live, "live", "school"), (demo, "demo", "demo")]:
        service = KnowledgeService(dsn, search_scope=scope, encoder_socket=path)
        assert [n["id"] for n in asyncio.run(service.search_knowledge("睡不着"))["nodes"]] == [expected]
