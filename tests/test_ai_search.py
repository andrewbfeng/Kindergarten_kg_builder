"""The opt-in Agent index must never reuse a website vector or private text."""
import asyncio
import json
import os
import socketserver
import threading

import psycopg
from psycopg.types.json import Jsonb
import pytest

from conftest import ROOT, kg, share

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
    share(conn, key)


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
    share(graph, "safe")
    assert graph.execute("SELECT body FROM kg_ai_source").fetchall() == [(body,)]


def test_freshness_and_withdrawal_at_read_time(graph):
    add(graph, "case", "游戏", purpose="合作")
    graph.execute("""INSERT INTO kg_ai_vector
                     SELECT id,fingerprint,array_fill(1.0, ARRAY[1024])::vector FROM kg_ai_source""")

    def current():
        return graph.execute("SELECT id,embedding IS NOT NULL FROM kg_ai_current").fetchall()

    assert current() == [("case", True)]
    graph.execute("UPDATE kg_node SET props=props || '{\"teacher\":\"王老师\"}'")
    share(graph, "case")
    assert current() == [("case", True)]
    graph.execute("UPDATE kg_node SET props=props || '{\"purpose\":\"交流\"}'")
    share(graph, "case")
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
            share(graph, "nap")
            return super().encode(texts, **kwargs)

    graph.execute("UPDATE kg_node SET name='旧标题' WHERE id='nap'")
    share(graph, "nap")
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


def test_context_fields_use_only_the_filtered_projection(graph):
    add(graph, "spring", "春天", purpose="观察", age_group=["中班 4-5"], teacher="张老师")
    add(graph, "park", "公园", "Resource", is_community=True, safety_notes="远离水边", owner="李老师")
    add(graph, "invalid", "果园", "Resource", is_community="private")
    add(graph, "unsafe", "操场", "Resource", safety_notes="电话 13800000000")
    fields = dict(graph.execute("SELECT id, fields FROM kg_ai_current").fetchall())
    assert fields == {"spring": {"purpose": "观察", "age_group": ["中班 4-5"]},
                      "park": {"is_community": True, "safety_notes": "远离水边"},
                      "invalid": {}}


def context(topic="春天", **options):
    from knowledge import KnowledgeService
    service = KnowledgeService(kg.DSN, search_scope="live")
    return asyncio.run(service.get_teaching_context(topic, **options))


def test_context_filters_before_limit_and_versions_only_public_content(graph):
    add(graph, "a", "春天", age_group=["小班 3-4"])
    add(graph, "b", "春天散步", age_group=["中班 4-5"], purpose="找花", teacher="private")
    add(graph, "c", "春天唱歌")
    result = context(age_group="中班", limit=1)
    assert result["mode"] == "keyword" and result["fallback"] == "encoder_unavailable"
    [case] = result["cases"]
    assert case["id"] == "b" and case["name"] == "春天散步" and case["match"] == "keyword"
    assert case["fields"] == {"purpose": "找花", "age_group": ["中班 4-5"]}
    assert case["source"] == "/#kg=live&node=b" and case["version"]
    assert not result["truncated"] and "private" not in str(result)
    graph.execute("UPDATE kg_node SET props=props || '{\"teacher\":\"王老师\"}' WHERE id='b'")
    share(graph, "b")
    assert context(age_group="中班 4-5")["cases"] == [case]
    graph.execute("UPDATE kg_node SET props=props || '{\"purpose\":\"找树\"}' WHERE id='b'")
    share(graph, "b")
    assert context(age_group="中班")["cases"][0]["version"] != case["version"]
    for empty in [context(age_group="大班"), context("不存在")]:
        for key in ("cases", "activities", "resources", "guidelines", "theories", "philosophies", "relations"):
            assert empty[key] == []
    for args in (dict(limit=0), dict(limit=6), dict(age_group="初三"), dict(topic=" ")):
        with pytest.raises(ValueError):
            context(**args)


def link(conn, source, kind, target):
    conn.execute("""INSERT INTO kg_edge(id,src,type,dst,props)
                    VALUES (%s,%s,%s,%s,'{"note":"private link"}')""",
                 (f"{source}-{kind}-{target}", source, kind, target))
    share(conn, source)


def test_context_walks_two_visible_outgoing_hops_and_preserves_evidence(graph):
    add(graph, "c", "春天", age_group=["中班 4-5"])
    add(graph, "other", "雨天")
    add(graph, "walk", "找春天", "Activity", question="嫩芽在哪里？", dialogue="private")
    add(graph, "a", "园内花坛", "Resource", is_community=False)
    add(graph, "z", "公园", "Resource", is_community=True, safety_notes="结伴观察", location="private")
    add(graph, "t", "自然学习", "TheorySupport", key_points="主动观察")
    add(graph, "g", "出行要求", "GuidingPrinciple", requirement="结伴")
    add(graph, "parent", "上级文件", "GuidingPrinciple")
    add(graph, "third", "三级资料", "GuidingPrinciple")
    add(graph, "secret", "private", "Resource")
    add(graph, "hidden", "不可达", "Philosophy")
    add(graph, "unsafe", "张老师的记录", "Activity")
    graph.execute("INSERT INTO kg_ai_withheld VALUES ('secret')")
    link(graph, "c", "HAS_ACTIVITY", "walk")
    link(graph, "c", "HAS_ACTIVITY", "unsafe")
    for key in ("a", "z", "secret"):
        link(graph, "c", "USES_RESOURCE", key)
    link(graph, "secret", "ALIGNS_WITH", "hidden")
    link(graph, "other", "USES_RESOURCE", "z")
    link(graph, "c", "SUPPORTED_BY", "t")
    link(graph, "z", "SUPPORTED_BY", "t")
    link(graph, "c", "GOVERNED_BY", "g")
    link(graph, "g", "PART_OF", "parent")
    link(graph, "parent", "PART_OF", "g")
    link(graph, "parent", "PART_OF", "third")
    result = context(age_group="中班", prefer_community_resources=True)
    assert [n["id"] for n in result["resources"]] == ["z", "a"]
    assert result["resources"][0]["fields"] == {"is_community": True, "safety_notes": "结伴观察"}
    assert result["activities"][0]["fields"] == {"question": "嫩芽在哪里？"}
    assert [n["id"] for n in result["guidelines"]] == ["g", "parent"]
    assert [n["id"] for n in result["theories"]] == ["t"]
    assert result["philosophies"] == []
    assert {r["src"] for r in result["relations"] if r["dst"] == "t"} == {"c", "z"}
    assert all(set(r) == {"src", "type", "dst"} for r in result["relations"])
    assert not any(term in str(result) for term in ("private", "other", "secret", "hidden", "unsafe", "third"))
    assert not result["truncated"]
    assert [r["id"] for r in context()["resources"]] == ["a", "z"]


def test_context_bounds_size_and_never_leaves_dangling_references(graph):
    add(graph, "c", "春天")
    for i in range(60):
        key = f"park{i:02}"
        add(graph, key, "公园", "Resource", is_community=i == 59)
        link(graph, "c", "USES_RESOURCE", key)
    small = context(prefer_community_resources=True)
    assert small["resources"][0]["id"] == "park59"
    assert small["truncated"] and len(small["resources"]) <= 23
    graph.execute("""UPDATE kg_node SET props=jsonb_build_object('description',repeat('花',3900))
                     WHERE label='Resource'""")
    share(graph, *(f"park{i:02}" for i in range(60)))
    large = context()
    assert large["truncated"] and large["resources"]
    assert len(json.dumps(large, ensure_ascii=False).encode()) <= 32768
    assert {r["dst"] for r in large["relations"]} == {n["id"] for n in large["resources"]}
    graph.execute("UPDATE kg_node SET props=jsonb_build_object('purpose',repeat('花',3900)) WHERE id='c'")
    share(graph, "c")
    for i in range(4):
        add(graph, f"c{i}", "春天", purpose="树" * 3900)
    roots = context(limit=5)
    assert roots["truncated"] and len(json.dumps(roots, ensure_ascii=False).encode()) <= 32768


def test_context_hidden_after_withdrawal_and_resource_age_conflicts(graph):
    add(graph, "c", "春天", age_group=["中班 4-5"])
    for name, ages in (("one", ["全园"]), ("two", ["大班 5-6"]), ("three", ["中班 4-5"])):
        add(graph, name, "公园", "Resource", age_suitability=ages)
        link(graph, "c", "USES_RESOURCE", name)
    assert [n["id"] for n in context(age_group="中班")["resources"]] == ["one", "three"]
    graph.execute("INSERT INTO kg_ai_withheld VALUES ('c')")
    assert not context()["cases"] and not context()["relations"]


def test_context_hybrid_scope_checks_and_single_encoder_call(graph, encoder):
    from knowledge import KnowledgeService
    import search_service

    path, model = encoder
    add(graph, "nap", "午睡", age_group=["小班 3-4"])
    add(graph, "music", "音乐", "Resource")
    link(graph, "nap", "USES_RESOURCE", "music")
    search_service.index_agent_documents(graph, "live", model)
    model.calls.clear()
    service = KnowledgeService(kg.DSN, search_scope="live", encoder_socket=path)
    result = asyncio.run(service.get_teaching_context("睡不着", age_group="小班"))
    assert result["cases"][0]["match"] == "semantic" and result["resources"][0]["id"] == "music"
    assert result["mode"] == "hybrid" and len(model.calls) == 1
    for scope in (None, "demo"):
        with pytest.raises(PermissionError):
            asyncio.run(KnowledgeService(kg.DSN, search_scope=scope).get_teaching_context("午睡"))


def test_withdrawal_blocks_all_five_reads_and_both_link_directions(graph):
    from knowledge import KnowledgeService

    add(graph, "case", "远足", purpose="探索", origin="private", teacher="private")
    add(graph, "park", "公园", "Resource", availability="private")
    link(graph, "case", "USES_RESOURCE", "park")
    graph.execute("INSERT INTO kg_ai_withheld VALUES ('case')")
    service = KnowledgeService(kg.DSN, search_scope="live")

    async def check():
        assert (await service.search_knowledge("远足"))["nodes"] == []
        assert (await service.get_teaching_context("远足"))["cases"] == []
        for reader in (service, KnowledgeService(kg.DSN)):
            assert await reader.search_nodes("远足") == {"nodes": []}
            with pytest.raises(ValueError, match="未找到节点"):
                await reader.get_node("case")
            for endpoint in ("case", "park"):
                assert await reader.related_nodes(endpoint) == {"edges": []}
            assert await reader.search_nodes("private") == {"nodes": []}
            assert (await reader.get_node("park"))["props"] == {}

    asyncio.run(check())


def test_publication_is_internal_until_exact_version_is_shared(graph):
    import search_service
    from test_embed import StubModel

    graph.execute("INSERT INTO kg_node(id,label,name) VALUES ('story','Case','故事')")
    assert graph.execute("SELECT id FROM kg_ai_source").fetchall() == []
    model = StubModel()
    search_service.index_agent_documents(graph, "live", model)
    assert not model.calls
    share(graph, "story")
    graph.execute(MIGRATION.read_text())
    assert graph.execute("SELECT id FROM kg_ai_source").fetchall() == [("story",)]
    graph.execute("UPDATE kg_node SET embedding=array_fill(1.0, ARRAY[1024])::vector")
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == [("story",)]
    graph.execute("UPDATE kg_node SET name='改写'")
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == []
    graph.execute("UPDATE kg_node SET name='故事'")
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == []
    share(graph, "story")
    graph.execute("DELETE FROM kg_node")
    graph.execute("INSERT INTO kg_node(id,label,name) VALUES ('story','Case','故事')")
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == []
    share(graph, "story")
    graph.execute("TRUNCATE kg_node CASCADE")
    graph.execute("INSERT INTO kg_node(id,label,name) VALUES ('story','Case','故事')")
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == []


def test_outgoing_edge_change_resets_its_approval(graph):
    add(graph, "a", "远足")
    add(graph, "b", "郊游")
    add(graph, "park", "公园", "Resource")

    def visible():
        return {row[0] for row in graph.execute("SELECT id FROM kg_ai_current")}

    graph.execute("INSERT INTO kg_edge(id,type,src,dst) VALUES ('e','USES_RESOURCE','a','park')")
    assert visible() == {"b", "park"}
    share(graph, "a")
    graph.execute("UPDATE kg_edge SET props=props")
    assert visible() == {"a", "b", "park"}
    graph.execute("UPDATE kg_edge SET src='b'")
    assert visible() == {"park"}
    share(graph, "a", "b")
    graph.execute("DELETE FROM kg_edge")
    assert visible() == {"a", "park"}
    share(graph, "b")
    graph.execute("TRUNCATE kg_edge")
    assert visible() == set()


def test_basic_queries_also_reject_mismatched_scope(graph):
    from knowledge import KnowledgeService

    add(graph, "live", "远足")
    wrong = KnowledgeService(kg.DSN, search_scope="demo")
    for read in (wrong.get_node, wrong.search_nodes, wrong.related_nodes):
        with pytest.raises(PermissionError):
            asyncio.run(read("live"))


def test_review_file_only_authorizes_exact_safe_versions(graph, tmp_path, monkeypatch, capsys):
    import ai_access

    path = tmp_path / "review.json"
    monkeypatch.setenv("KG_AI_ADMIN_DSN", kg.DSN)
    graph.execute("""INSERT INTO kg_node(id,label,name,props) VALUES
        ('a','Case','远足','{"purpose":"探索","teacher":"private"}'),
        ('b','Resource','公园','{"safety_notes":"结伴"}'),
        ('c','Resource','联系张老师','{}')""")
    graph.execute("INSERT INTO kg_edge(id,type,src,dst) VALUES ('e','USES_RESOURCE','a','b')")

    def review():
        path.unlink(missing_ok=True)
        ai_access.main(["live", "review", str(path)])
        assert path.stat().st_mode & 0o077 == 0
        assert "private" not in path.read_text() and "张老师" not in path.read_text()
        return json.loads(path.read_text())

    def apply(audience, rows):
        path.write_text(json.dumps(rows))
        ai_access.main(["live", audience, str(path)])

    rows = review()
    assert [r["id"] for r in rows] == ["a", "b", "c"]
    assert rows[0]["fields"] == {"purpose": "探索"}
    assert rows[0]["links"] == [["USES_RESOURCE", "b"]]
    assert not rows[2]["eligible"]
    with pytest.raises(ValueError):
        apply("agent", rows)
    with pytest.raises(ValueError):
        ai_access.main(["demo", "agent", str(path)])
    graph.execute("UPDATE kg_node SET name='绿地' WHERE id='b'")
    with pytest.raises(ValueError):
        apply("agent", rows[:2])
    assert graph.execute("SELECT count(*) FROM kg_ai_current").fetchone() == (0,)
    rows = review()
    apply("agent", rows[:1])
    apply("public", rows[1:2])
    assert graph.execute("SELECT src,dst FROM kg_ai_link").fetchall() == [("a", "b")]
    assert [r["audience"] for r in review()] == ["agent", "public", "internal"]
    apply("internal", review()[:1])
    with pytest.raises(ValueError):
        apply("agent", rows[:1])
    assert graph.execute("SELECT id FROM kg_ai_current").fetchall() == [("b",)]
    assert graph.execute("SELECT * FROM kg_ai_link").fetchall() == []
    assert "远足" not in capsys.readouterr().out
