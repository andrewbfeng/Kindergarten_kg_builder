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
