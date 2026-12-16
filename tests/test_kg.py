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


def test_wrong_embedding_size():
    from unittest.mock import Mock

    import pytest

    model = Mock()
    model.encode.return_value = [[0.] * 768]
    with pytest.raises(ValueError, match="1024"):
        kg.encode_vectors(model, ["text"])
