"""Teacher search with a real Unix socket, disposable pgvector databases and a stub encoder."""
import os
import threading

import psycopg
import pytest

import search_service as service
from conftest import kg
from test_embed import StubModel


@pytest.fixture
def databases(monkeypatch, sample):
    live, demo = os.getenv("KG_TEST_DSN"), os.getenv("KG_TEST_DEMO_DSN")
    if not live or not demo:
        pytest.skip("needs two disposable databases")
    assert live != demo
    for scope, dsn in (("demo", demo), ("live", live)):
        monkeypatch.setattr(kg, "DSN", dsn)
        kg.cmd_init(None)
        with kg.connect() as conn:
            conn.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
            node = dict(sample["nodes"][0], id=scope)
            kg.upsert_graph(conn.cursor(), {"nodes": [node], "edges": []})
    monkeypatch.setenv("KG_DEMO_DSN", demo)
    return live, demo


def pending(dsn):
    with psycopg.connect(dsn) as conn:
        return conn.execute("SELECT count(*) FROM kg_node WHERE embedding IS NULL").fetchone()[0]


def test_demo_rollout_only_indexes_demo_and_skips_unchanged(databases, monkeypatch):
    live, demo = databases
    monkeypatch.setenv("KG_SEARCH", "demo")
    model = StubModel()
    service.index_pending(model)
    assert (pending(live), pending(demo)) == (1, 0)
    service.index_pending(model)
    assert len(model.calls) == 1


def test_all_indexes_both_and_retries_after_one_database_fails(databases, monkeypatch, sample):
    live, demo = databases
    monkeypatch.setenv("KG_SEARCH", "all")
    model = StubModel()
    monkeypatch.setenv("KG_DEMO_DSN", "host=/nonexistent dbname=kg_demo")
    service.index_pending(model)
    assert (pending(live), pending(demo)) == (0, 1)
    monkeypatch.setenv("KG_DEMO_DSN", demo)
    node = dict(sample["nodes"][0], id="live", props={"name": "午睡方法"})
    with kg.connect() as conn:
        kg.upsert_graph(conn.cursor(), {"nodes": [node], "edges": []})
    assert pending(live) == 1
    service.index_pending(model)
    assert (pending(live), pending(demo)) == (0, 0)
    assert [kg.node_content(node)] in model.calls


def test_service_reuses_one_model_for_index_and_queries(databases, monkeypatch, tmp_path):
    monkeypatch.setenv("KG_SEARCH", "all")
    monkeypatch.setattr(service, "SOCKET", str(tmp_path / "query.sock"))
    model = StubModel()
    loads = []
    monkeypatch.setattr(kg, "load_model", lambda: loads.append(True) or model)
    with service.create_server() as server:
        service.index_pending(server.model)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for scope in ("demo", "live"):
                assert service.lookup(scope, "怎么\n午睡") == [scope]
            assert loads == [True]
            assert model.calls[-2:] == [[kg.query_text("怎么\n午睡")]] * 2
        finally:
            server.shutdown()
            thread.join()


def test_background_repeats_every_30_seconds_and_serializes_inference(monkeypatch, tmp_path):
    started, release, queried = threading.Event(), threading.Event(), threading.Event()

    class SlowModel(StubModel):
        def encode(self, texts, **kwargs):
            if texts == ["document"]:
                started.set()
                release.wait(2)
            else:
                queried.set()
            return super().encode(texts, **kwargs)

    monkeypatch.setattr(kg, "load_model", SlowModel)
    monkeypatch.setattr(service, "SOCKET", str(tmp_path / "query.sock"))
    monkeypatch.setattr(service, "index_pending", lambda model: kg.encode(model, ["document"]))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        return len(waits) == 2

    with service.create_server() as server:
        index = threading.Thread(target=service.run_indexer, args=(server.model, wait))
        index.start()
        assert started.wait(2)
        query = threading.Thread(target=kg.encode, args=(server.model, ["query"]))
        query.start()
        try:
            assert not queried.wait(0.1)
        finally:
            release.set()
            index.join(2)
            query.join(2)
        assert queried.is_set() and waits == [30, 30]


def test_service_limits_document_size_before_tokenization(monkeypatch):
    stub = StubModel()
    monkeypatch.setattr(kg, "load_model", lambda: stub)
    model = service.SharedModel()
    kg.encode(model, ["中" * 50000])
    assert stub.max_seq_length == 512
    assert len(stub.calls[0][0]) <= 4096
