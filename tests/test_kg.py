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
    assert 'MERGE (n:Case {id: "cs-nap"}) SET n:ChildGrowthTheme' in cypher
    legacy = dict(next(n for n in sample["nodes"] if n["id"] == "cs-nap"), subtype="DailyCare")
    legacy_cypher = kg.to_cypher({"nodes": [legacy], "edges": []})
    assert 'MERGE (n:Case {id: "cs-nap"}) SET n:DailyCare' in legacy_cypher
    assert ('MATCH (a:Case {id: "cs-nap"}), (b:Resource {id: "rs-nap-room"}) '
            'MERGE (a)-[r:USES_RESOURCE]->(b)') in cypher
    merges = [l for l in cypher.splitlines() if l.startswith(("MERGE", "MATCH"))]
    assert len(merges) == len(sample["nodes"]) + len(sample["edges"])


def test_activity_belongs_to_a_case_without_replacing_its_subtype():
    case_fields = {p["key"]: p for p in kg.ONTOLOGY["labels"]["Case"]["properties"]}
    assert case_fields["case_format"]["zh"] == "形式"
    assert case_fields["case_format"]["options"] == ["主题式活动", "项目式学习"]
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


def test_examples_use_current_case_subtypes_and_old_graphs_still_validate(sample):
    current = kg.ONTOLOGY["labels"]["Case"]["subtypes"]
    cases = [n for n in sample["nodes"] if n["label"] == "Case"]
    assert all(n["subtype"] in current for n in cases)
    assert "ChildGrowthTheme" in {n["subtype"] for n in cases}
    assert {n["props"]["case_format"] for n in cases if "case_format" in n["props"]} == {"主题式活动", "项目式学习"}
    for old in ("DailyCare", "LearningActivity", "Play", "Outdoor", "HealthSafety", "Transition",
                "HomeSchool", "Festival"):
        cases[0]["subtype"] = old
        assert kg.validate(sample) == []
    cases[0]["subtype"] = "UnknownCase"
    assert any("unknown subtype" in error for error in kg.validate(sample))


def test_legacy_case_format_is_canonical_in_search_text_and_cypher():
    case = {"id": "old", "label": "Case", "props": {"name": "旧案例", "case_format": "主题活动"}}
    assert "形式: 主题式活动" in kg.node_content(case)
    assert '`case_format`: "主题式活动"' in kg.to_cypher({"nodes": [case], "edges": []})
    case["props"]["case_format"] = "其他"
    assert any("invalid choice for case_format" in e for e in kg.validate({"nodes": [case]}))


def test_case_planning_fields_and_maturity(sample):
    fields = {p["key"]: p for p in kg.ONTOLOGY["labels"]["Case"]["properties"]}
    assert set(fields) == {"name", "case_format", "origin", "purpose", "age_group", "domain",
                           "theme_network", "summary_reflection", "teacher", "maturity"}
    assert fields["origin"]["zh"] == "案例缘起"
    assert fields["summary_reflection"]["zh"] == "案例总结与反思"
    assert fields["theme_network"]["type"] == "mindmap"
    assert fields["theme_network"]["branches"] == ["主要活动", "活动形式", "关键问题"]
    assert fields["maturity"]["options"] == ["草稿", "试行", "结项", "获奖"]
    assert fields["maturity"]["default"] == "草稿"
    cases = [n["props"] for n in sample["nodes"] if n["label"] == "Case"]
    assert all(p.keys() <= fields.keys() and p["maturity"] in fields["maturity"]["options"] for p in cases)
    assert any(p.get("origin") and p.get("theme_network") and p.get("summary_reflection") for p in cases)


def test_case_mindmap_and_maturity_validation(sample):
    case = next(n for n in sample["nodes"] if n["id"] == "cs-nap")
    props = case["props"]
    for stage in ("草稿", "试行", "结项", "获奖", "最佳实践"):
        props["maturity"] = stage
        assert kg.validate(sample, draft=True) == []
    props["maturity"] = "未知"
    assert any("maturity" in err for err in kg.validate(sample, draft=True))
    props["maturity"] = "草稿"
    for bad in ("文字", {}, [1], [{"title": " ", "ideas": ["讨论"]}],
                [{"title": "问题", "ideas": "不是列表"}], [{"title": "问题", "ideas": [1]}],
                [{"title": "问题", "ideas": [""]}], [{"title": "问题", "ideas": [], "extra": {}}]):
        props["theme_network"] = bad
        assert any("theme_network" in err for err in kg.validate(sample, draft=True)), bad


def test_cypher_stores_nested_case_network_as_json(sample):
    import json
    graph = kg.to_cypher(sample)
    case = next(n for n in sample["nodes"] if n["id"] == "cs-nap")
    network = json.dumps(case["props"]["theme_network"], ensure_ascii=False)
    assert f"`theme_network`: {json.dumps(network, ensure_ascii=False)}" in graph


def test_philosophy_fields_and_examples(sample):
    fields = kg.ONTOLOGY["labels"]["Philosophy"]["properties"]
    assert [p["key"] for p in fields] == ["name", "statement", "explanation", "do", "dont", "origin", "domain"]
    for node in sample["nodes"]:
        if node["label"] == "Philosophy":
            assert not {"priority", "tags"}.intersection(node["props"])
    legacy = {"label": "Philosophy", "props": {"name": "倾听", "priority": "核心", "tags": ["旧标签"]}}
    assert kg.node_content(legacy) == "[办园理念/Philosophy]\n理念名称: 倾听"


def test_resource_scope_is_independent_of_subtype(sample):
    spec = kg.ONTOLOGY["labels"]["Resource"]
    assert set(spec["subtypes"]) == {"Space", "Facility", "Material", "Tool", "Digital", "Human"}
    fields = {field["key"]: field for field in spec["properties"]}
    assert fields["is_community"]["type"] == "boolean"
    assert fields["is_community"]["default"] is False
    resources = [n for n in sample["nodes"] if n["label"] == "Resource"]
    assert {n["props"]["is_community"] for n in resources} == {True, False}
    for subtype in spec["subtypes"]:
        node = {"id": "r", "label": "Resource", "subtype": subtype, "props": {"name": "测试资源"}}
        graph = {"nodes": [node], "edges": []}
        for flag, scope in [(True, "园外"), (False, "园内")]:
            node["props"]["is_community"] = flag
            assert kg.validate(graph) == []
            assert scope in kg.node_content(node)
            assert f"`is_community`: {str(flag).lower()}" in kg.to_cypher(graph)
        for bad in ("false", 1, 0, [], None):
            node["props"]["is_community"] = bad
            assert any("is_community" in e for e in kg.validate(graph, draft=True))


def test_philosophy_subtypes_keep_existing_fields_and_alignment_direction():
    spec = kg.ONTOLOGY["labels"]["Philosophy"]
    assert list(spec["subtypes"]) == [
        "CoreValue", "EducationView", "PracticeRule", "CurriculumView",
        "DevelopmentNeed", "DevelopmentGoal", "KeyExperience", "EducationVision",
    ]
    assert [p["key"] for p in spec["properties"] if p.get("required")] == ["name", "statement"]
    node = {"id": "experience", "label": "Philosophy", "subtype": "KeyExperience",
            "props": {"name": "对照观察记录", "statement": "比较不同来源的记录，修正判断。"}}
    case = {"id": "flowers", "label": "Case", "props": {"name": "花与昆虫", "purpose": "观察"}}
    edge = {"id": "link", "type": "ALIGNS_WITH", "from": "experience", "to": "flowers"}
    assert any("not allowed" in e for e in kg.validate({"nodes": [case, node], "edges": [edge]}))


def test_curriculum_directions_and_domain(curriculum):
    assert kg.validate(curriculum) == []
    goal, need, *_ = curriculum["nodes"]
    for e in curriculum["edges"]:
        reverse = {**e, "from": e["to"], "to": e["from"]}
        for bad in (reverse, dict(e, to="exp"), dict(e, to=e["from"])):
            assert kg.validate(dict(curriculum, edges=[bad]), draft=True)
        assert kg.validate(dict(curriculum, edges=[e, dict(e, id="again")]))
    for bad in ("语言", ["社会", "新领域"], ["社会", "社会"], None):
        goal["props"]["domain"] = bad
        assert kg.validate(curriculum)
    del goal["props"]["domain"]
    assert not kg.validate(curriculum)
    need["props"]["domain"] = ["语言"]
    assert kg.validate(curriculum)
    del need["props"]["domain"]
    assert not kg.validate(dict(curriculum, edges=[dict(curriculum["edges"][0], type="PART_OF")]))
