"""Validation shared by submission and publication. No access to private graph fields."""
import re

import kg

# Search only the fields exposed by the integration. kg_node.content also
# includes staff names and private notes. New fields require explicit review.
FIELDS = {
    "Case": ["case_format", "origin", "purpose", "age_group", "domain", "theme_network",
             "summary_reflection", "maturity"],
    "Activity": ["category", "organization", "question", "content"],
    "Resource": ["is_community", "description", "quantity", "specs", "age_suitability",
                 "safety_notes", "availability", "condition", "tags"],
    "Philosophy": ["statement", "explanation", "do", "dont", "origin"],
    "TheorySupport": ["author", "key_points", "citation", "year", "credibility", "tags"],
    "GuidingPrinciple": ["issuer", "level", "doc_number", "requirement", "strength",
                         "check_method", "effective_date", "tags"],
}


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[\w.-]{1,128}", value)


def valid_props(props, spec):
    if not isinstance(props, dict):
        return False
    fields = {f["key"]: f for f in spec["properties"]}
    for key, value in props.items():
        field = fields.get(key)
        if not field:
            return False
        if field["type"] == "mindmap":
            if not kg.valid_mindmap(value):
                return False
        elif field["type"] == "boolean":
            if not isinstance(value, bool):
                return False
        else:
            multiple = field.get("multi") or field["type"] == "tags"
            if bool(multiple) != isinstance(value, list):
                return False
            for item in value if multiple else [value]:
                if not isinstance(item, str) or ("options" in field and item not in field["options"]):
                    return False
    return True


def validate_additions(graph, existing, triples, *, publish=False):
    """existing maps relevant published node IDs to labels, triples contain (id,type,src,dst)."""
    nodes, edges = graph["nodes"], graph["edges"]
    if not nodes and not edges:
        raise ValueError("稿件不能为空")
    for n in nodes:
        label = n.get("label")
        props = n.get("props")
        if (n.keys() - {"id", "label", "subtype", "props"} or not valid_id(n.get("id"))
                or not isinstance(label, str) or label not in FIELDS
                or n.get("subtype") is not None and not isinstance(n["subtype"], str)
                or not valid_props(props, kg.ONTOLOGY["labels"][label])
                or props.keys() - {"name", *FIELDS[label]} or not props.get("name", "").strip()):
            raise ValueError("节点字段无效，请检查 ID、名称、类型和可共享属性")
        if n["id"] in existing:
            raise ValueError("节点 ID 已发布")
        if publish and any(f.get("required") and not props.get(f["key"], "").strip()
                           for f in kg.ONTOLOGY["labels"][label]["properties"]):
            raise ValueError("请先补齐必填属性")
    edge_ids = {row[0] for row in triples}
    links = {tuple(row[1:]) for row in triples}
    for e in edges:
        kind = e.get("type")
        if (e.keys() - {"id", "type", "from", "to", "props"}
                or not all(valid_id(e.get(k)) for k in ("id", "from", "to"))
                or e["from"] == e["to"] or not isinstance(kind, str)
                or kind not in kg.ONTOLOGY["relationships"]
                or not valid_props(e.get("props", {}), kg.ONTOLOGY["relationships"][kind])):
            raise ValueError("关系字段无效")
        if e["id"] in edge_ids or (kind, e["from"], e["to"]) in links:
            raise ValueError("关系已存在")
        edge_ids.add(e["id"])
    refs = [{"id": key, "label": label, "props": {"name": key}} for key, label in existing.items()]
    if kg.validate({"nodes": nodes + refs, "edges": edges}, draft=True):
        raise ValueError("检查子类型、重复 ID、关系方向及端点")
