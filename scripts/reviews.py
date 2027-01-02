"""Validation shared by submission and publication. No access to private graph fields."""
import re
import unicodedata

import kg

# Search only the fields exposed by the integration. kg_node.content also
# includes staff names and private notes. New fields require explicit review.
FIELDS = {
    "Case": ["case_format", "origin", "purpose", "age_group", "domain", "theme_network",
             "summary_reflection", "maturity"],
    "Activity": ["category", "organization", "question", "content"],
    "Resource": ["is_community", "description", "quantity", "specs", "age_suitability",
                 "safety_notes", "availability", "condition", "tags"],
    "Philosophy": ["statement", "explanation", "do", "dont", "origin", "domain"],
    "TheorySupport": ["author", "key_points", "citation", "year", "credibility", "tags"],
    "GuidingPrinciple": ["issuer", "level", "doc_number", "requirement", "strength",
                         "check_method", "effective_date", "tags"],
}


# Only teaching fields projected by kg_ai_source can be revised. In particular
# an Agent must never overwrite a field whose previous value it cannot read.
REVISION_FIELDS = {
    "Case": ["case_format", "purpose", "age_group", "domain", "summary_reflection", "maturity"],
    "Activity": FIELDS["Activity"],
    "Resource": ["description", "specs", "age_suitability", "safety_notes", "tags", "is_community"],
    "Philosophy": ["statement", "explanation", "do", "dont"],
    "TheorySupport": ["key_points", "tags"],
    "GuidingPrinciple": ["level", "requirement", "strength", "check_method"],
}


def draft_ontology(label, revisions):
    """投稿前查询可用节点类型、属性、枚举、子类型和关系方向。label 可选，例如 Activity。"""
    if label is not None and label not in FIELDS:
        raise ValueError("未知类型，可省略 label 获取全部类型")
    labels = {}
    for kind, allowed in FIELDS.items():
        if label and kind != label:
            continue
        spec = kg.ONTOLOGY["labels"][kind]
        labels[kind] = {
            "zh": spec["zh"], "subtypes": spec["subtypes"],
            "revision_fields": REVISION_FIELDS[kind] if revisions else [],
            "properties": [
                {**field, "multi": bool(field.get("multi") or field["type"] == "tags"),
                 "required": bool(field.get("required"))}
                for field in spec["properties"] if field["key"] in ("name", *allowed)
            ],
        }
    return {
        "labels": labels, "relationships": kg.ONTOLOGY["relationships"],
        "guidance": ("required 为发布必填，multi 使用数组，mindmap 使用 [{title, ideas: [文字]}]。"
                     "关系另核对 fromSubtype 和 toSubtype，字段 subtype 限定适用子类型。"
                     "目标回应需要、经验支撑目标、目标落实愿景。PART_OF 只表示层级，经验与需要可经目标追溯。"
                     "活动目标和过程写入 Activity.content，探究问题写入 question，勿只保留名称或猜测字段。"
                     "资源从 Case 关联，按 from → to 方向提交。HAS_ACTIVITY 的 sequence 用字符串。"
                     "分批补关系可引用本稿节点、AI 可查节点或同账号 list_drafts(status='approved') "
                     "中 graph.nodes 仍在园内且类型一致的 ID。历史节点可能已撤销或删除，先用 validate_draft 核对。勿填写个人信息。"
                     "补录先用 get_node 核对当前库 ID，或用 search_nodes 按核心名称查 Case。未找到或多项匹配请老师核对，勿另建主节点。"
                     "完整 MCP 请求体上限 16384 字节，发送前按 UTF-8 分批，无法精确计量时预留封装空间。"
                     "跨批引用等端点通过审核，413 缩小失败批次，写入超时先查稿号，勿自动重投。"),
        "activity_example": {"id": "ac-visit", "label": "Activity",
                             "props": {"name": "观察蝴蝶", "category": "参访", "organization": "小组",
                                       "question": "蝴蝶怎样取食？", "content": "目标是观察取食行为。分组观察并记录。"}},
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


class DuplicateCase(ValueError):
    pass


def ensure_distinct_cases(nodes, existing):
    """Compare only names available to this caller. Never auto-merge similar titles."""
    def title(name):
        value = ''.join(unicodedata.normalize("NFKC", name).casefold().split())
        value = re.sub(r'^(?:[托小中大]班)?(?:主题活动|主题案例|教学案例)?[《「“](.+)[》」”]$', r'\1', value)
        return value

    by_title = {}
    for key, name in existing:
        by_title.setdefault(title(name), []).append(key)
    for node in nodes:
        props = node.get("props")
        if node.get("label") != "Case" or not isinstance(props, dict) or not isinstance(props.get("name"), str):
            continue
        name = title(props["name"])
        if name in by_title:
            ids = "、".join(sorted(by_title[name])[:5])
            raise DuplicateCase(f"发现同名案例（{ids}）。请核对主节点，补录只提交新增资料和关联。"
                                "不同案例请在名称中注明班级或学期。")
        by_title[name] = [node["id"]]


def field_hint(props, spec):
    """Only echo ontology keys, never untrusted field names or values."""
    if isinstance(props, dict):
        for field in spec["properties"]:
            key = field["key"]
            if key in props and not valid_props({key: props[key]}, spec):
                return f"请核对 props.{key}。"
    return ""


def validate_additions(graph, existing, triples, *, publish=False, first_index=1):
    """Check reference labels at submission and the current graph at publication."""
    nodes, edges = graph["nodes"], graph["edges"]
    if not nodes and not edges:
        raise ValueError("稿件不能为空")
    for index, n in enumerate(nodes, 1):
        label = n.get("label")
        props = n.get("props")
        if (n.keys() - {"id", "label", "subtype", "props"} or not valid_id(n.get("id"))
                or not isinstance(label, str) or label not in FIELDS
                or n.get("subtype") is not None and not isinstance(n["subtype"], str)
                or not valid_props(props, kg.ONTOLOGY["labels"][label])
                or props.keys() - {"name", *FIELDS[label]} or not props.get("name", "").strip()):
            hint = f"节点 {index}。"
            if isinstance(label, str) and label in FIELDS:
                hint += field_hint(props, kg.ONTOLOGY["labels"][label])
            if label == "Activity":
                raise ValueError(hint + "活动字段无效，请查 get_ontology。目标与过程写入 props.content，"
                                 "不要使用 purpose 或 process，也不要删减为仅有名称")
            raise ValueError(hint + "节点字段无效，请用 get_ontology 检查 ID、名称、类型和可共享属性")
        if label == "Philosophy" and "domain" in props:
            field = next(p for p in kg.ONTOLOGY["labels"][label]["properties"] if p["key"] == "domain")
            if not kg.valid_domain(props["domain"], n.get("subtype"), field):
                raise ValueError(f"节点 {index}。仅儿童发展目标可选填 domain，使用不重复的发展领域数组")
        if n["id"] in existing:
            raise ValueError("节点 ID 已发布")
        if publish and any(f.get("required") and not props.get(f["key"], "").strip()
                           for f in kg.ONTOLOGY["labels"][label]["properties"]):
            raise ValueError("请先补齐必填属性")
    edge_ids = {row[0] for row in triples}
    links = {tuple(row[1:]) for row in triples}
    labels = dict(existing)
    labels.update((n["id"], (n["label"], n.get("subtype"))) for n in nodes)
    missing = set()
    for e in edges:
        kind = e.get("type")
        if not all(valid_id(e.get(k)) for k in ("id", "from", "to")):
            raise ValueError("关系和端点需要有效 ID")
        if not isinstance(kind, str) or kind not in kg.ONTOLOGY["relationships"]:
            raise ValueError(f"{e['id']} 的关系类型无效，请用 get_ontology 核对")
        if e["from"] == e["to"]:
            raise ValueError(f"关系 {e['id']} 的起点和终点不能相同")
        if (e.keys() - {"id", "type", "from", "to", "props"}
                or not valid_props(e.get("props", {}), kg.ONTOLOGY["relationships"][kind])):
            hint = field_hint(e.get("props"), kg.ONTOLOGY["relationships"][kind])
            raise ValueError(f"关系 {e['id']} 字段无效。{hint}请用 get_ontology 核对 {kind} 的属性及格式")
        link = (kind, e["from"], e["to"])
        if e["id"] in edge_ids:
            raise ValueError(f"关系 ID {e['id']} 重复或已存在")
        if link in links:
            raise ValueError(f"关系 {e['id']} 重复或已存在，请核对关系类型、起点和终点")
        edge_ids.add(e["id"])
        links.add(link)
        missing.update(key for key in link[1:] if key not in labels)
    if missing:
        hint = ("暂未发布，原稿已保留。请核对节点是否被撤销或删除，修正引用后刷新。" if publish else
                "请核对 ID、本稿节点、同账号 list_drafts(status='approved') 的新增节点或 AI 共享范围。历史节点可能已撤销或删除，请老师核实，勿自动重建。")
        examples = "、".join(sorted(missing)[:5]) + ("…" if len(missing) > 5 else "")
        raise ValueError(f"{len(missing)} 个关系端点不可用（{examples}）。{hint}")
    used = {key for e in edges for key in (e["from"], e["to"])}
    refs = [{"id": key, "label": existing[key][0], "subtype": existing[key][1], "props": {"name": key}}
            for key in used.intersection(existing)]
    if kg.validate({"nodes": nodes + refs, "edges": edges}, draft=True):
        for index, e in enumerate(edges, first_index):
            spec = kg.ONTOLOGY["relationships"][e["type"]]
            (src, start), (dst, end) = labels[e["from"]], labels[e["to"]]
            if problem := kg.subtype_error(spec, start, end):
                raise ValueError(f"关系 {index}（{e['id']}）子类型或方向不符。{problem}，请核对 get_ontology")
            if (src not in spec["from"] or dst not in spec["to"] or
                    spec.get("sameLabel") and src != dst):
                raise ValueError(f"关系 {e['id']} 的端点类型或方向错误，请用 get_ontology 核对 {e['type']}")
        raise ValueError("请检查节点子类型、字段和重复 ID")


def addition_issues(graph, existing, triples):
    """Use the save validator once on success. Localize failures without further DB reads."""
    try:
        validate_additions(graph, existing, triples)
        return []
    except ValueError as error:
        if not graph["edges"]:
            raise
        if graph["nodes"]:
            validate_additions({"nodes": graph["nodes"], "edges": []}, existing, triples)
        summary = str(error)
    labels = dict(existing)
    labels.update((n["id"], (n["label"], n.get("subtype"))) for n in graph["nodes"])
    seen = list(triples)
    issues = []
    for index, edge in enumerate(graph["edges"], 1):
        if len(issues) == 50:
            issues.append({"message": "仅列出前 50 个关系问题，请修正后重新预检"})
            break
        refs = {k: labels[k] for k in (edge.get("from"), edge.get("to")) if valid_id(k) and k in labels}
        try:
            validate_additions({"nodes": [], "edges": [edge]}, refs, seen, first_index=index)
        except ValueError as error:
            issues.append({"index": index, "message": str(error)})
        else:
            seen.append((edge["id"], edge["type"], edge["from"], edge["to"]))
    return issues or [{"message": summary}]


# Both submission and approval resolve the versions from the filtered view.
EDITABLE_SQL = """
    SELECT id, label, name, props, base_version FROM public.kg_mcp_editable
    WHERE scope=%s AND id=ANY(%s) AND subtype IS DISTINCT FROM 'Human'
"""


def revision_ids(graph):
    updates = graph.get("updates")
    if (graph.keys() != {"nodes", "edges", "updates"} or graph["nodes"] != [] or graph["edges"] != []
            or not isinstance(updates, list) or not updates):
        raise ValueError("修订稿仅可包含非空 updates")
    ids = set()
    for u in updates:
        if (not isinstance(u, dict) or u.keys() != {"id", "base_version", "props"}
                or not valid_id(u["id"]) or u["id"] in ids):
            raise ValueError("每个修订节点需要唯一 ID、base_version 和 props")
        ids.add(u["id"])
    return list(ids)


def revision_diff(updates, rows):
    by_id = {r["id"]: r for r in rows}
    diff = []
    for u in updates:
        node = by_id.get(u["id"])
        if not node or u["base_version"] != node["base_version"]:
            raise ValueError("节点版本或共享状态已变化，请重新用 get_node 核对")
        label, props = node["label"], u["props"]
        if (not props or not valid_props(props, kg.ONTOLOGY["labels"][label])
                or props.keys() - set(REVISION_FIELDS[label])):
            raise ValueError("修订字段无效，请查询 get_ontology 的 revision_fields 和字段类型")
        before = {k: node["props"].get(k) for k in props}
        for value in props.values():
            items = value if isinstance(value, list) else [value]
            if not items or any(isinstance(item, str) and not item.strip() for item in items):
                raise ValueError("修订不能清空字段")
        if before == props:
            raise ValueError("请只提交有变化的节点")
        diff.append({"id": u["id"], "label": label, "name": node["name"], "before": before, "after": props})
    return diff
