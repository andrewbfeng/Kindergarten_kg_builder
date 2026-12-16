"""Schema and loader against a real Postgres + pgvector.

These tests DELETE all graph data in the target database, so they only run
when KG_TEST_DSN points at a throw-away database, e.g.
    KG_TEST_DSN=postgresql://kg:kg@localhost:5432/kg_test pytest
"""
import argparse
import json
import os

import pytest

from conftest import SAMPLE_PATH, kg

DSN = os.environ.get("KG_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="set KG_TEST_DSN to a throw-away database to run DB tests")


@pytest.fixture
def db(monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    monkeypatch.setattr(kg, "DSN", DSN)
    kg.cmd_init(None)
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=True, force=False))
    with psycopg.connect(DSN, autocommit=True) as conn:
        yield conn


def count(conn, table):
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def test_load_is_idempotent(db, sample):
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=False, force=False))
    assert count(db, "kg_node") == len(sample["nodes"])
    assert count(db, "kg_edge") == len(sample["edges"])


def test_db_rejects_edge_not_in_ontology(db):
    import psycopg
    with pytest.raises(psycopg.errors.RaiseException, match="not allowed"):
        db.execute("INSERT INTO kg_edge (id, type, src, dst) VALUES ('bad', 'USES_RESOURCE', 'rs-sink', 'cs-nap')")
    with pytest.raises(psycopg.errors.RaiseException, match="same label"):
        db.execute("INSERT INTO kg_edge (id, type, src, dst) VALUES ('bad', 'PART_OF', 'cs-nap', 'rs-sink')")


def test_export_round_trip(db, sample, tmp_path):
    out = tmp_path / "export.json"
    kg.cmd_export(argparse.Namespace(file=out))
    exported = json.loads(out.read_text(encoding="utf-8"))
    assert kg.validate(exported) == []
    assert {n["id"] for n in exported["nodes"]} == {n["id"] for n in sample["nodes"]}
    assert {(e["type"], e["from"], e["to"]) for e in exported["edges"]} == \
           {(e["type"], e["from"], e["to"]) for e in sample["edges"]}


def test_case_gaps_view(db):
    assert count(db, "kg_case_gaps WHERE no_resource OR no_principle OR no_philosophy OR no_theory") == 0
    db.execute("DELETE FROM kg_edge WHERE src = 'cs-nap' AND type = 'SUPPORTED_BY'")
    row = db.execute("SELECT no_theory FROM kg_case_gaps WHERE id = 'cs-nap'").fetchone()
    assert row == (True,)


def test_example_queries_run(db):
    sql = (kg.ROOT / "db" / "queries.sql").read_text(encoding="utf-8")
    for stmt in [s for s in sql.split(";") if any(l.strip() and not l.strip().startswith("--") for l in s.splitlines())]:
        db.execute(stmt).fetchall()


def test_embed_incremental_reload_and_search(db, sample, monkeypatch, tmp_path, capsys):
    from unittest.mock import Mock

    nap = next(n for n in sample["nodes"] if n["id"] == "cs-nap")
    texts = []

    class FakeModel:
        def encode(self, batch, **kwargs):
            texts.extend(batch)
            return [[1., 0.] + [0.] * 1022 if text == kg.node_content(nap) or text.startswith("Instruct:")
                    else [0., 1.] + [0.] * 1022 for text in batch]

    load = Mock(return_value=FakeModel())
    monkeypatch.setattr(kg, "load_model", load)
    kg.cmd_embed(None)
    assert sorted(texts) == sorted(kg.node_content(n) for n in sample["nodes"])
    assert count(db, "kg_node WHERE vector_dims(embedding) = 1024") == len(sample["nodes"])
    load.assert_called_once()

    texts.clear()
    kg.cmd_load(argparse.Namespace(file=SAMPLE_PATH, replace=False, force=False))
    kg.cmd_embed(None)
    assert not texts
    load.assert_called_once()  # no model startup when there is nothing to do

    nap["props"]["purpose"] = "帮助孩子午睡"
    changed = tmp_path / "changed.json"
    changed.write_text(json.dumps(sample), encoding="utf-8")
    kg.cmd_load(argparse.Namespace(file=changed, replace=False, force=False))
    assert db.execute("SELECT id FROM kg_node WHERE embedding IS NULL").fetchall() == [("cs-nap",)]
    kg.cmd_embed(None)
    assert texts == [kg.node_content(nap)]

    capsys.readouterr()
    kg.cmd_search(argparse.Namespace(query="帮助孩子午睡入睡"))
    assert texts[-1].startswith("Instruct: ")
    assert texts[-1].endswith("\nQuery: 帮助孩子午睡入睡")
    results = capsys.readouterr().out.splitlines()
    assert len(results) == 5
    assert "cs-nap" in results[0] and "1.0000" in results[0]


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
