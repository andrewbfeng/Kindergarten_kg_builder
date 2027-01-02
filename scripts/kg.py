#!/usr/bin/env python3
"""Kindergarten KG command-line tool.

    python scripts/kg.py validate  data/sample_graph.json
    python scripts/kg.py init                         # create schema + register ontology
    python scripts/kg.py load      data/sample_graph.json
    python scripts/kg.py export    out.json           # Postgres -> builder JSON
    python scripts/kg.py cypher    data/sample_graph.json > graph.cypher   # -> Neo4j
    python scripts/kg.py embed                        # fill missing node vectors (requirements-embed.txt)
    python scripts/kg.py search    "帮助孩子午睡入睡"   # semantic search over nodes

The JSON format is the one the visual builder (builder/index.html) exports:
    {"nodes": [{"id", "label", "subtype", "props": {...}}],
     "edges": [{"id", "type", "from", "to", "props": {...}}]}

Database connection: env var KG_DSN (default postgresql://kg:kg@localhost:5432/kg).
Embedding model: env var KG_EMBED_MODEL, a model name or local folder (default Qwen/Qwen3-Embedding-0.6B).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ONTOLOGY_PATH = ROOT / "ontology" / "ontology.json"
SCHEMA_PATH = ROOT / "db" / "schema.sql"
DSN = os.environ.get("KG_DSN", "postgresql://kg:kg@localhost:5432/kg")
EMBED_MODEL = os.environ.get("KG_EMBED_MODEL", "Qwen/Qwen3-Embedding-0.6B")
EMBED_DIM = 1024  # must match vector(1024) in db/schema.sql
QUERY_TASK = "Given a question about kindergarten care practice, retrieve relevant knowledge graph entries"


def load_json(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


ONTOLOGY = load_json(ONTOLOGY_PATH)


def canonical_node(n: dict) -> dict:
    """Read older graph formats without changing the original record."""
    props = n.get("props", {})
    if n.get("label") == "Case" and props.get("case_format") == "主题活动":
        return {**n, "props": {**props, "case_format": "主题式活动"}}
    if n.get("label") == "Resource":
        community = n.get("subtype") == "Community"
        if community or "is_community" not in props:
            return {**n, "subtype": None if community else n.get("subtype"),
                    "props": {"is_community": community, **props}}
    return n


# --------------------------------------------------------------------- validate
def valid_mindmap(value) -> bool:
    def text(item):
        return isinstance(item, str) and bool(item.strip())

    return isinstance(value, list) and all(
        isinstance(branch, dict) and branch.keys() == {"title", "ideas"}
        and text(branch["title"]) and isinstance(branch["ideas"], list)
        and all(text(idea) for idea in branch["ideas"])
        for branch in value
    )


def subtype_error(spec, source_subtype, target_subtype):
    if not spec.get("fromSubtype"):
        return ""
    start, end = spec["fromSubtype"], spec["toSubtype"]
    if source_subtype == start and target_subtype == end:
        return ""
    names = ONTOLOGY["labels"]["Philosophy"]["subtypes"]
    return f"{spec['zh']} 需要 {names[start].split(' – ')[0]} → {names[end].split(' – ')[0]}"


def valid_domain(value, subtype, field):
    return (subtype == field["subtype"] and isinstance(value, list)
            and all(item in field["options"] for item in value) and len(set(value)) == len(value))


def validate(graph: dict, *, draft: bool = False) -> list[str]:
    """Return a list of problems; empty list means the graph fits the ontology."""
    errors: list[str] = []
    labels, rels = ONTOLOGY["labels"], ONTOLOGY["relationships"]
    nodes: dict[str, dict] = {}
    for n in graph.get("nodes", []):
        nid = n.get("id")
        if not nid:
            errors.append(f"node without id: {n}")
            continue
        if nid in nodes:
            errors.append(f"duplicate node id {nid}")
        nodes[nid] = n
        spec = labels.get(n.get("label"))
        if not spec:
            errors.append(f"{nid}: unknown label {n.get('label')!r}")
            continue
        n = canonical_node(n)
        subtype = n.get("subtype")
        if subtype and subtype not in spec["subtypes"] and subtype not in spec.get("legacySubtypes", {}):
            errors.append(f"{nid}: unknown subtype {n['subtype']!r} for {n['label']}")
        props = n.get("props", {})
        for p in spec["properties"]:
            key = p["key"]
            value = props.get(key)
            if p.get("subtype") and key in props and not valid_domain(value, subtype, p):
                errors.append(f"{nid}: invalid {key} for {subtype}")
            if p["type"] == "boolean" and key in props and not isinstance(value, bool):
                errors.append(f"{nid}: expected a boolean for {key}")
            if p["type"] == "mindmap" and key in props and not valid_mindmap(value):
                errors.append(f"{nid}: invalid branches for {key}")
            legacy = key == "maturity" and value == "最佳实践"
            if (key in ("case_format", "organization", "maturity") and value is not None
                    and not legacy and value not in p["options"]):
                errors.append(f"{nid}: invalid choice for {key}")
            if p["type"] == "references" and value is not None:
                if not isinstance(value, list) or any(
                    not isinstance(ref, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s/]\S*", ref)
                    for ref in value
                ):
                    errors.append(f"{nid}: expected a list of addresses for {key}")
            if p.get("required") and (not draft or p["key"] == "name") and not props.get(p["key"]):
                errors.append(f"{nid} ({props.get('name', '?')}): missing required property '{p['key']}' ({p['zh']})")
    seen = set()
    for e in graph.get("edges", []):
        eid, rt = e.get("id"), e.get("type")
        spec = rels.get(rt)
        if not spec:
            errors.append(f"edge {eid}: unknown relationship type {rt!r}")
            continue
        s, d = nodes.get(e.get("from")), nodes.get(e.get("to"))
        if not s or not d:
            errors.append(f"edge {eid}: dangling endpoint {e.get('from')} -> {e.get('to')}")
            continue
        if s["label"] not in spec["from"] or d["label"] not in spec["to"]:
            errors.append(f"edge {eid}: ({s['label']})-[{rt}]->({d['label']}) not allowed by ontology")
        if spec.get("sameLabel") and s["label"] != d["label"]:
            errors.append(f"edge {eid}: {rt} must connect the same label")
        if problem := subtype_error(spec, s.get("subtype"), d.get("subtype")):
            errors.append(f"edge {eid}: {problem}")
        if e["from"] == e["to"]:
            errors.append(f"edge {eid}: self-loop")
        key = (rt, e["from"], e["to"])
        if key in seen:
            errors.append(f"edge {eid}: duplicate {key}")
        seen.add(key)
    return errors


def node_content(n: dict) -> str:
    """Flatten a node into one text block: used for full-text and embeddings."""
    n = canonical_node(n)
    spec = ONTOLOGY["labels"][n["label"]]
    parts = [f"[{spec['zh']}/{n['label']}" + (f"/{n['subtype']}" if n.get("subtype") else "") + "]"]
    props = n.get("props", {})
    for p in spec["properties"]:
        v = props.get(p["key"])
        if p["type"] == "references" or v in (None, "", []):
            continue
        if p["key"] == "is_community":
            parts.append("资源归属: 园外 · 社区资源" if v else "资源归属: 园内")
            continue
        if p["type"] == "mindmap":
            v = "\n".join(branch["title"] + "：" + "、".join(branch["ideas"]) for branch in v)
        elif isinstance(v, list):
            v = "、".join(map(str, v))
        parts.append(f"{p['zh']}: {v}")
    return "\n".join(parts)


# --------------------------------------------------------------------- db
def connect():
    try:
        import psycopg
    except ImportError:
        sys.exit("psycopg is required: pip install -r requirements.txt")
    return psycopg.connect(DSN)


def register_ontology(cur) -> None:
    for label, s in ONTOLOGY["labels"].items():
        cur.execute(
            """INSERT INTO kg_label (label, zh, definition, subtypes, properties)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (label) DO UPDATE SET zh=EXCLUDED.zh, definition=EXCLUDED.definition,
                   subtypes=EXCLUDED.subtypes, properties=EXCLUDED.properties""",
            (label, s["zh"], s["definition"], json.dumps(s["subtypes"], ensure_ascii=False),
             json.dumps(s["properties"], ensure_ascii=False)))
    for rt, s in ONTOLOGY["relationships"].items():
        register_relation(cur, rt, s)


def register_relation(cur, rt, s):
    cur.execute(
        """INSERT INTO kg_rel_type (rel_type, zh, meaning, from_labels, to_labels, same_label, properties,
                                 from_subtype, to_subtype)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
           ON CONFLICT (rel_type) DO UPDATE SET zh=EXCLUDED.zh, meaning=EXCLUDED.meaning,
               from_labels=EXCLUDED.from_labels, to_labels=EXCLUDED.to_labels,
               same_label=EXCLUDED.same_label, properties=EXCLUDED.properties,
               from_subtype=EXCLUDED.from_subtype, to_subtype=EXCLUDED.to_subtype""",
        (rt, s["zh"], s["meaning"], s["from"], s["to"], bool(s.get("sameLabel")),
         json.dumps(s["properties"], ensure_ascii=False), s.get("fromSubtype"), s.get("toSubtype")))


def migrate_curriculum(cur):
    """Only extend the #116 registry. No node, edge or approval rewrites."""
    cur.execute("LOCK TABLE kg_node, kg_edge, kg_rel_type IN SHARE ROW EXCLUSIVE MODE")
    cur.execute("SELECT subtypes, properties FROM kg_label WHERE label='Philosophy' FOR UPDATE")
    row = cur.fetchone()
    spec = ONTOLOGY["labels"]["Philosophy"]
    if not row or not {"DevelopmentNeed", "DevelopmentGoal", "KeyExperience"} <= row[0].keys():
        raise ValueError("Apply #116 before the curriculum upgrade")
    subtypes, fields = row
    vision = spec["subtypes"]["EducationVision"]
    domain = next(p for p in spec["properties"] if p["key"] == "domain")
    existing = [p for p in fields if p["key"] == "domain"]
    if subtypes.get("EducationVision", vision) != vision or existing and existing != [domain]:
        raise ValueError("Conflicting Philosophy registry")
    if not existing:
        # Never begin projecting a formerly unregistered property under an old AI approval.
        cur.execute("SELECT 1 FROM kg_node WHERE label='Philosophy' AND props ? 'domain' LIMIT 1")
        if cur.fetchone():
            raise ValueError("Review legacy Philosophy domain fields before upgrade")
        fields.append(domain)
    if not existing or "EducationVision" not in subtypes:
        subtypes["EducationVision"] = vision
        cur.execute("UPDATE kg_label SET subtypes=%s,properties=%s WHERE label='Philosophy'",
                    (json.dumps(subtypes), json.dumps(fields)))
    cur.execute((ROOT / "db/curriculum.sql").read_text(encoding="utf-8"))
    for key, rule in ONTOLOGY["relationships"].items():
        if "fromSubtype" not in rule:
            continue
        cur.execute("""SELECT zh, meaning, from_labels, to_labels, same_label, properties,
                              from_subtype, to_subtype FROM kg_rel_type WHERE rel_type=%s""", (key,))
        current = cur.fetchone()
        if not current:
            register_relation(cur, key, rule)
        elif current != (rule["zh"], rule["meaning"], rule["from"], rule["to"], False,
                         rule["properties"], rule["fromSubtype"], rule["toSubtype"]):
            raise ValueError(f"Conflicting relationship {key}")


def cmd_curriculum(args):
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SET LOCAL search_path=public,pg_temp")
        cur.execute("SET LOCAL lock_timeout='5s'")
        cur.execute("SELECT scope FROM public.kg_ai_binding")
        if cur.fetchall() != [(args.scope,)]:
            raise ValueError("Scope mismatch")
        migrate_curriculum(cur)
        for name in ("ai_search", "mcp_drafts"):
            cur.execute((ROOT / "db" / (name + ".sql")).read_text(encoding="utf-8"))


def cmd_init(_args) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        cur.execute((ROOT / "db/curriculum.sql").read_text(encoding="utf-8"))
        register_ontology(cur)
    print("schema created, ontology registered")


def upsert_graph(cur, graph):
    for n in graph["nodes"]:
        n = canonical_node(n)
        props = n.get("props", {})
        cur.execute(
            """INSERT INTO kg_node (id, label, subtype, name, props, content, created_by)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (id) DO UPDATE SET label=EXCLUDED.label, subtype=EXCLUDED.subtype,
                   name=EXCLUDED.name, props=EXCLUDED.props, content=EXCLUDED.content,
                   embedding = CASE WHEN kg_node.content = EXCLUDED.content
                                    THEN kg_node.embedding END""",
            (n["id"], n["label"], n.get("subtype") or None, props.get("name", n["id"]),
             json.dumps(props, ensure_ascii=False), node_content(n),
             props.get("teacher") or props.get("contributor")))
    for e in graph["edges"]:
        cur.execute(
            """INSERT INTO kg_edge (id, type, src, dst, props) VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (type, src, dst) DO UPDATE SET props=EXCLUDED.props""",
            (e["id"], e["type"], e["from"], e["to"], json.dumps(e.get("props", {}), ensure_ascii=False)))


def read_graph(cur):
    cur.execute("SELECT id, label, subtype, props FROM kg_node ORDER BY label, id")
    nodes = [canonical_node({"id": i, "label": l, "subtype": s, "props": p}) for i, l, s, p in cur.fetchall()]
    cur.execute("SELECT id, type, src, dst, props FROM kg_edge ORDER BY id")
    edges = [{"id": i, "type": t, "from": s, "to": d, "props": p} for i, t, s, d, p in cur.fetchall()]
    return {"nodes": nodes, "edges": edges}


def cmd_load(args) -> None:
    graph = load_json(args.file)
    errors = validate(graph)
    if errors and not args.force:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(f"{len(errors)} validation error(s); fix them or use --force")
    with connect() as conn, conn.cursor() as cur:
        register_ontology(cur)
        if args.replace:
            cur.execute("TRUNCATE kg_edge, kg_chunk, kg_node")
        upsert_graph(cur, graph)
    print(f"loaded {len(graph['nodes'])} nodes, {len(graph['edges'])} edges")


def cmd_export(args) -> None:
    with connect() as conn, conn.cursor() as cur:
        graph = read_graph(cur)
        nodes, edges = graph["nodes"], graph["edges"]
    Path(args.file).write_text(json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=1),
                               encoding="utf-8")
    print(f"exported {len(nodes)} nodes, {len(edges)} edges to {args.file}")


# --------------------------------------------------------------------- embeddings
def query_text(q: str) -> str:
    """Qwen3-Embedding query format; documents are embedded without an instruction."""
    return f"Instruct: {QUERY_TASK}\nQuery:{q}"


def load_model():
    try:
        import torch
        from sentence_transformers import SentenceTransformer
    except ImportError:
        sys.exit("embedding libraries missing: see requirements-embed.txt")
    # bfloat16 halves memory (about 1.2 GB) so it fits next to Postgres on a 4 GB server
    return SentenceTransformer(EMBED_MODEL, device="cpu", model_kwargs={"torch_dtype": torch.bfloat16})


def encode(model, texts: list[str]) -> list[str]:
    """Vectors as pgvector literals ('[0.1,...]')."""
    out = []
    for v in model.encode(texts, normalize_embeddings=True):
        if len(v) != EMBED_DIM:
            raise ValueError(f"model gives {len(v)}-dim vectors, schema needs {EMBED_DIM}")
        out.append("[" + ",".join(f"{float(x):.7g}" for x in v) + "]")
    return out


def embed_nodes(conn, model, batch: int = 4) -> int:
    """Commit one small batch at a time and retry nodes edited during inference."""
    total = 0
    while True:
        rows = conn.execute("""SELECT id, COALESCE(content, name) FROM kg_node
                               WHERE embedding IS NULL ORDER BY id LIMIT %s""", (batch,)).fetchall()
        conn.commit()  # no open transaction during inference
        if not rows:
            return total
        vectors = encode(model, [text for _, text in rows])
        with conn.transaction(), conn.cursor() as cur:
            cur.executemany(
                """UPDATE kg_node SET embedding = %s::vector
                   WHERE id = %s AND embedding IS NULL AND COALESCE(content, name) = %s""",
                [(v, nid, text) for v, (nid, text) in zip(vectors, rows, strict=True)])
            total += cur.rowcount


def search(conn, model, q: str, k: int = 5) -> list[tuple]:
    """(id, name, score) of the k nodes closest to the question; score 1 = same direction."""
    vec = encode(model, [query_text(q)])[0]
    return conn.execute("""SELECT id, name, 1 - (embedding <=> %s::vector) FROM kg_node
                           WHERE embedding IS NOT NULL ORDER BY embedding <=> %s::vector LIMIT %s""",
                        (vec, vec, k)).fetchall()


def cmd_embed(_args) -> None:
    with connect() as conn:
        conn.autocommit = True  # model download may take minutes
        todo = conn.execute("SELECT count(*) FROM kg_node WHERE embedding IS NULL").fetchone()[0]
        if not todo:
            print("all nodes already have embeddings")
            return
        print(f"embedding {todo} node(s) with {EMBED_MODEL} ...")
        print(f"filled {embed_nodes(conn, load_model())} node embedding(s)")


def cmd_search(args) -> None:
    with connect() as conn:
        for nid, name, score in search(conn, load_model(), args.query, args.k):
            print(f"{score:.3f}  {name}  ({nid})")


# --------------------------------------------------------------------- neo4j
def cypher_value(v) -> str:
    return json.dumps(v, ensure_ascii=False)  # JSON strings/arrays/numbers are valid Cypher literals


def cypher_map(d: dict) -> str:
    items = [f"`{k}`: {cypher_value(v)}" for k, v in d.items()
             if v not in (None, "") and not isinstance(v, dict)]
    return "{" + ", ".join(items) + "}"


def to_cypher(graph: dict) -> str:
    out = ["// Generated by scripts/kg.py cypher – run in Neo4j Browser or cypher-shell"]
    for label in ONTOLOGY["labels"]:
        out.append(f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE;")
    for n in graph["nodes"]:
        n = canonical_node(n)
        props = {"id": n["id"], "subtype": n.get("subtype"), **n.get("props", {})}
        if "theme_network" in props:
            # Neo4j properties cannot contain nested maps.
            props["theme_network"] = json.dumps(props["theme_network"], ensure_ascii=False)
        extra = f":{n['subtype']}" if n.get("subtype") else ""
        out.append(f"MERGE (n:{n['label']} {{id: {cypher_value(n['id'])}}}) SET n{extra} SET n += {cypher_map(props)};")
    labels = {n["id"]: n["label"] for n in graph["nodes"]}
    for e in graph["edges"]:
        out.append(
            f"MATCH (a:{labels[e['from']]} {{id: {cypher_value(e['from'])}}}), "
            f"(b:{labels[e['to']]} {{id: {cypher_value(e['to'])}}}) "
            f"MERGE (a)-[r:{e['type']}]->(b) SET r += {cypher_map({'id': e['id'], **e.get('props', {})})};")
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init", help="create schema and register ontology")
    p = sub.add_parser("migrate-curriculum", help="extend a bound teacher site with course relations")
    p.add_argument("--scope", choices=("demo", "live"), required=True)
    p = sub.add_parser("validate", help="check a graph JSON against the ontology")
    p.add_argument("file")
    p = sub.add_parser("load", help="load a graph JSON into Postgres (upsert)")
    p.add_argument("file")
    p.add_argument("--replace", action="store_true", help="delete existing graph first")
    p.add_argument("--force", action="store_true", help="load even with validation errors")
    p = sub.add_parser("export", help="export Postgres graph to JSON")
    p.add_argument("file")
    p = sub.add_parser("cypher", help="convert graph JSON to Neo4j Cypher")
    p.add_argument("file")
    sub.add_parser("embed", help="compute missing node embeddings (needs requirements-embed.txt)")
    p = sub.add_parser("search", help="semantic search over nodes (after embed)")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5, help="number of results")
    args = ap.parse_args()

    if args.cmd == "validate":
        errors = validate(load_json(args.file))
        print("\n".join(errors) if errors else "OK – graph matches the ontology")
        sys.exit(1 if errors else 0)
    elif args.cmd == "cypher":
        sys.stdout.write(to_cypher(load_json(args.file)))
    else:
        {"init": cmd_init, "migrate-curriculum": cmd_curriculum, "load": cmd_load, "export": cmd_export,
         "embed": cmd_embed, "search": cmd_search}[args.cmd](args)


if __name__ == "__main__":
    main()
