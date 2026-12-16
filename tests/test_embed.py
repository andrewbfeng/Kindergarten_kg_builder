"""Embeddings (issue #9) with a stub model: no download, no network.

DB tests need KG_TEST_DSN (a throw-away database), like tests/test_db.py.
"""
import argparse
import json
import os

import pytest

from conftest import SAMPLE_PATH, kg

DSN = os.environ.get("KG_TEST_DSN")
needs_db = pytest.mark.skipif(not DSN, reason="set KG_TEST_DSN to a throw-away database to run DB tests")


class StubModel:
    """Points texts that mention 午睡 one way and all others another way."""

    def __init__(self, dim=kg.EMBED_DIM):
        self.dim, self.calls = dim, []

    def encode(self, texts, normalize_embeddings=True):
        self.calls.append(list(texts))
        return [[1.0, 0.0] + [0.0] * (self.dim - 2) if "午睡" in t else [0.0, 1.0] + [0.0] * (self.dim - 2)
                for t in texts]


def test_query_uses_instruction_format():
    q = kg.query_text("帮助孩子午睡入睡")
    assert q.startswith("Instruct: ") and q.endswith("\nQuery:帮助孩子午睡入睡")


def test_wrong_vector_size_is_an_error():
    with pytest.raises(ValueError, match="1024"):
        kg.encode(StubModel(dim=768), ["x"])


@pytest.fixture
def db(monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    monkeypatch.setattr(kg, "DSN", DSN)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    with psycopg.connect(DSN, autocommit=True) as conn:
        yield conn


def missing(conn):
    return conn.execute("SELECT count(*) FROM kg_node WHERE embedding IS NULL").fetchone()[0]


@needs_db
def test_embed_fills_nodes_with_plain_content(db, sample):
    model = StubModel()
    assert kg.embed_nodes(db, model) == len(sample["nodes"])
    assert missing(db) == 0
    assert max(map(len, model.calls)) <= 4
    assert db.execute("SELECT DISTINCT vector_dims(embedding) FROM kg_node").fetchall() == [(1024,)]
    texts = [t for call in model.calls for t in call]
    stored = [r[0] for r in db.execute("SELECT content FROM kg_node")]
    assert sorted(texts) == sorted(stored), "documents are embedded as their content, no instruction"
    assert not any(t.startswith("Instruct:") for t in texts)


@needs_db
def test_embed_skips_unchanged_and_redoes_changed(db, sample, tmp_path):
    kg.embed_nodes(db, StubModel())
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=False, force=False))
    model = StubModel()
    assert kg.embed_nodes(db, model) == 0 and model.calls == []

    sample["nodes"][0]["props"]["name"] += "（修改）"
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    kg.cmd_load(argparse.Namespace(file=changed, replace=False, force=False))
    assert missing(db) == 1
    assert kg.embed_nodes(db, model) == 1
    assert missing(db) == 0
    assert model.calls == [[kg.node_content(sample["nodes"][0])]]


@needs_db
def test_search_uses_query_instruction_and_ranks(db):
    kg.embed_nodes(db, StubModel())
    model = StubModel()
    hits = kg.search(db, model, "帮助孩子午睡入睡", k=3)
    assert model.calls == [[kg.query_text("帮助孩子午睡入睡")]]
    assert len(hits) == 3
    for node_id, _name, score in hits:
        content = db.execute("SELECT content FROM kg_node WHERE id = %s", (node_id,)).fetchone()[0]
        assert "午睡" in content and score == pytest.approx(1.0)


@needs_db
def test_embed_and_search_commands(db, monkeypatch, capsys):
    monkeypatch.setattr(kg, "load_model", StubModel)
    kg.cmd_embed(None)
    assert missing(db) == 0
    monkeypatch.setattr(kg, "load_model", lambda: pytest.fail("no model needed"))
    kg.cmd_embed(None)
    monkeypatch.setattr(kg, "load_model", StubModel)
    kg.cmd_search(argparse.Namespace(query="午睡", k=2))
    out = capsys.readouterr().out
    assert "all nodes already have embeddings" in out
    assert out.strip().splitlines()[-1].startswith("1.000  ")


@needs_db
def test_embed_falls_back_to_name_for_null_content(db):
    db.execute("UPDATE kg_node SET content = NULL WHERE id = 'cs-nap'")
    model = StubModel()
    kg.embed_nodes(db, model)
    name, = db.execute("SELECT name FROM kg_node WHERE id = 'cs-nap'").fetchone()
    assert any(name in batch for batch in model.calls)
    assert missing(db) == 0


@needs_db
def test_embed_retries_when_content_changes_during_inference(db, monkeypatch):
    from unittest.mock import Mock

    db.execute("DELETE FROM kg_node WHERE id <> 'cs-nap'")
    calls = []

    def encode(batch, **kwargs):
        calls.append(batch)
        if len(calls) == 1:
            db.execute("UPDATE kg_node SET content = 'new text' WHERE id = 'cs-nap'")
        return [[float(len(calls))] + [0.] * 1023]

    monkeypatch.setattr(kg, "load_model", lambda: Mock(encode=encode))
    kg.cmd_embed(None)
    assert calls[1:] == [["new text"]]
    assert db.execute("SELECT (embedding::real[])[1] FROM kg_node").fetchone() == (2.,)
