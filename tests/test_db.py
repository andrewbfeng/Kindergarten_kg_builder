"""Schema and loader against a real Postgres + pgvector.

These tests DELETE all graph data in the target database, so they only run
when KG_TEST_DSN points at a throw-away database, e.g.
    KG_TEST_DSN=postgresql://kg:kg@localhost:5432/kg_test pytest
"""
import argparse
import json
import os

import pytest

from conftest import ROOT, SAMPLE_PATH, kg, share_sample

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


def test_project_activities_round_trip_with_media_and_representations(db):
    fields = db.execute("SELECT properties FROM kg_label WHERE label = 'Activity'").fetchone()[0]
    spec = {p["key"]: p for p in fields}
    assert spec["category"]["type"] == "text"
    assert spec["organization"]["options"] == ["个别", "小组", "集体", "亲子"]
    props = {
        "name": "第二次搭建", "category": "桥梁搭建", "time": "2026-05-08 09:30",
        "location": "建构区", "organization": "小组", "content": "在桥下加入支撑",
        "question": "怎样让桥更稳？", "dialogue": "桥中间为什么会塌？",
        "work_description": "虹桥的绘画和泥塑",
        "photos": ["s3://school/a,b.jpg", "s3://school/c.jpg"],
        "videos": ["s3://school/bridge.mp4"], "audio": ["s3://school/talk.m4a"],
        "works": ["s3://school/drawing.jpg", "https://example.org/clay.jpg"],
    }
    assert props.keys() <= spec.keys()
    for key in ("photos", "videos", "audio", "works"):
        assert spec[key]["multi"] is True
    graph = {"nodes": [
        {"id": "bridge", "label": "Case", "props": {"name": "了解虹桥", "purpose": "探索结构",
                                                  "case_format": "项目式学习"}},
        {"id": "first", "label": "Activity", "props": {"name": "第一次搭建", "category": "桥梁搭建"}},
        {"id": "second", "label": "Activity", "props": props},
    ], "edges": [
        {"id": "r1", "type": "HAS_ACTIVITY", "from": "bridge", "to": "first", "props": {"sequence": "1"}},
        {"id": "r2", "type": "HAS_ACTIVITY", "from": "bridge", "to": "second", "props": {"sequence": "2"}},
    ]}
    assert kg.validate(graph) == []
    with db.transaction(), db.cursor() as cur:
        kg.upsert_graph(cur, graph)
        result = kg.read_graph(cur)
    assert next(n for n in result["nodes"] if n["id"] == "second")["props"] == props
    assert [e for e in result["edges"] if e["from"] == "bridge"] == graph["edges"]
    content, = db.execute("SELECT content FROM kg_node WHERE id = 'second'").fetchone()
    assert all(props[key] in content for key in ("question", "content", "dialogue", "work_description"))


def test_case_subtype_registry_and_round_trip(db):
    expected = {
        "ChildGrowthTheme": "幼儿成长主题活动",
        "CubeSpaceInquiry": "魔方空间探究活动",
        "SeasonalFestival": "四季节气节庆活动",
        "InterestClub": "兴趣培育社团活动",
    }
    assert kg.ONTOLOGY["labels"]["Case"]["subtypes"] == expected
    assert db.execute("SELECT subtypes FROM kg_label WHERE label = 'Case'").fetchone() == (expected,)
    properties, = db.execute("SELECT properties FROM kg_label WHERE label = 'Case'").fetchone()
    formats = [p for p in properties if p["key"] == "case_format"]
    assert len(formats) == 1 and formats[0]["options"] == ["主题式活动", "项目式学习"]
    cases = [{"id": key + str(i), "label": "Case", "subtype": key,
              "props": {"name": name, "purpose": "探索", "case_format": form}}
             for key, name in expected.items() for i, form in enumerate(formats[0]["options"])]
    graph = {"nodes": cases, "edges": []}
    assert kg.validate(graph) == []
    with db.cursor() as cur:
        kg.upsert_graph(cur, graph)
        saved = kg.read_graph(cur)
    ids = {case["id"] for case in cases}
    assert [n for n in saved["nodes"] if n["id"] in ids] == sorted(cases, key=lambda n: n["id"])


def test_legacy_community_resource_survives_upgrade_and_export(db):
    old = {"id": "rs-park", "label": "Resource", "subtype": "Community", "props": {"name": "社区公园"}}
    graph = {"nodes": [old], "edges": []}
    assert not kg.validate(graph)
    assert "园外" in kg.node_content(old)
    cypher = kg.to_cypher(graph)
    assert "`is_community`: true" in cypher and "SET n:Community" not in cypher
    db.execute("INSERT INTO kg_node (id, label, subtype, name, props) VALUES (%s,%s,%s,%s,%s)",
               (old["id"], old["label"], old["subtype"], old["props"]["name"], json.dumps(old["props"])))
    db.execute("INSERT INTO kg_edge (id, type, src, dst) VALUES ('park-link','USES_RESOURCE','cs-nap','rs-park')")
    with db.cursor() as cur:
        saved = kg.read_graph(cur)
        park = next(n for n in saved["nodes"] if n["id"] == old["id"])
        assert park["subtype"] is None and park["props"]["is_community"] is True
        assert any(e["id"] == "park-link" and e["to"] == park["id"] for e in saved["edges"])
        kg.upsert_graph(cur, graph)
        cur.execute("SELECT subtype, props, content FROM kg_node WHERE id = 'rs-park'")
        subtype, props, content = cur.fetchone()
        assert subtype is None and props == {"name": "社区公园", "is_community": True}
        assert "园外" in content


def test_upgrade_philosophy_registry_only(db):
    import psycopg
    share_sample(db)
    keys = ["DevelopmentNeed", "DevelopmentGoal", "KeyExperience"]
    db.execute("UPDATE kg_label SET subtypes=subtypes-%s::text[] WHERE label='Philosophy'", (keys,))
    graph = kg.read_graph(db.cursor())
    access = db.execute("SELECT * FROM kg_ai_access ORDER BY id").fetchall()
    migration = (ROOT / "db/philosophy_subtypes.sql").read_text()
    for _ in range(2):
        db.execute(migration)
        assert dict(db.execute("SELECT label,subtypes FROM kg_label")) == {
            label: spec["subtypes"] for label, spec in kg.ONTOLOGY["labels"].items()}
        assert kg.read_graph(db.cursor()) == graph
        assert db.execute("SELECT * FROM kg_ai_access ORDER BY id").fetchall() == access

    with db.transaction(force_rollback=True):
        db.execute("""UPDATE kg_label SET subtypes=subtypes || '{"DevelopmentGoal":"其他含义"}'
                      WHERE label='Philosophy'""")
        with pytest.raises(psycopg.errors.RaiseException, match="Philosophy"):
            db.execute(migration)
