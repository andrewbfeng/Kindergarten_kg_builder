"""validate() and the Cypher export in scripts/kg.py."""
from conftest import kg


def test_sample_graph_is_valid(sample):
    assert kg.validate(sample) == []


def test_unknown_label(sample):
    sample["nodes"][0]["label"] = "Teacher"
    assert any("unknown label" in e for e in kg.validate(sample))


def test_unknown_subtype(sample):
    sample["nodes"][0]["subtype"] = "NoSuchSubtype"
    assert any("unknown subtype" in e for e in kg.validate(sample))


def test_missing_required_property(sample):
    case = next(n for n in sample["nodes"] if n["id"] == "cs-nap")
    del case["props"]["purpose"]
    assert any("missing required property 'purpose'" in e for e in kg.validate(sample))


def test_wrong_direction_is_rejected(sample):
    sample["edges"].append({"id": "bad", "type": "USES_RESOURCE", "from": "rs-sink", "to": "cs-nap", "props": {}})
    assert any("(Resource)-[USES_RESOURCE]->(Case) not allowed" in e for e in kg.validate(sample))


def test_part_of_must_join_same_label(sample):
    sample["edges"].append({"id": "bad", "type": "PART_OF", "from": "cs-nap", "to": "rs-sink", "props": {}})
    assert any("must connect the same label" in e for e in kg.validate(sample))


def test_dangling_edge(sample):
    sample["edges"].append({"id": "bad", "type": "USES_RESOURCE", "from": "cs-nap", "to": "rs-missing", "props": {}})
    assert any("dangling endpoint" in e for e in kg.validate(sample))


def test_duplicate_node_and_edge(sample):
    sample["nodes"].append(dict(sample["nodes"][0]))
    sample["edges"].append(dict(sample["edges"][0], id="dup"))
    errors = kg.validate(sample)
    assert any("duplicate node id" in e for e in errors)
    assert any("duplicate" in e and "edge dup" in e for e in errors)


def test_cypher_export(sample):
    cypher = kg.to_cypher(sample)
    for label in kg.ONTOLOGY["labels"]:
        assert f"FOR (n:{label}) REQUIRE n.id IS UNIQUE" in cypher
    assert 'MERGE (n:Case {id: "cs-nap"}) SET n:DailyCare' in cypher
    assert ('MATCH (a:Case {id: "cs-nap"}), (b:Resource {id: "rs-nap-room"}) '
            'MERGE (a)-[r:USES_RESOURCE]->(b)') in cypher
    merges = [l for l in cypher.splitlines() if l.startswith(("MERGE", "MATCH"))]
    assert len(merges) == len(sample["nodes"]) + len(sample["edges"])


def test_activity_belongs_to_a_case_without_replacing_its_subtype():
    case_fields = {p["key"]: p for p in kg.ONTOLOGY["labels"]["Case"]["properties"]}
    assert case_fields["case_format"]["options"] == ["主题活动", "项目式学习"]
    graph = {"nodes": [
        {"id": "c", "label": "Case", "subtype": "LearningActivity",
         "props": {"name": "了解蝴蝶", "purpose": "观察生长", "case_format": "主题活动"}},
        {"id": "a", "label": "Activity", "props": {"name": "参观基地", "category": "参访"}},
        {"id": "b", "label": "Activity", "props": {"name": "饲养毛毛虫", "category": "饲养"}},
    ], "edges": [
        {"id": "e1", "type": "HAS_ACTIVITY", "from": "c", "to": "a", "props": {"sequence": "1"}},
        {"id": "e2", "type": "HAS_ACTIVITY", "from": "c", "to": "b", "props": {"sequence": "2"}},
    ]}
    assert kg.validate(graph) == []
    assert 'MERGE (a)-[r:HAS_ACTIVITY]->(b)' in kg.to_cypher(graph)
    graph["edges"][0].update({"from": "a", "to": "c"})
    assert any("not allowed" in error for error in kg.validate(graph))


def test_media_addresses_stay_out_of_embedding_text():
    node = {"label": "Activity", "props": {"name": "搭桥", "dialogue": "桥面怎样加固？",
                                          "works": ["s3://archive/bridge.jpg"]}}
    content = kg.node_content(node)
    assert "桥面怎样加固" in content
    assert "s3://" not in content
