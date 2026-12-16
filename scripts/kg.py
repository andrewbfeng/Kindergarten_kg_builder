#!/usr/bin/env python3
"""Kindergarten KG command-line tool.

    python scripts/kg.py validate  data/sample_graph.json
    python scripts/kg.py init                         # create schema + register ontology
    python scripts/kg.py load      data/sample_graph.json
    python scripts/kg.py embed                        # fill missing node vectors
    python scripts/kg.py search    "帮助孩子午睡入睡"    # five closest nodes
    python scripts/kg.py export    out.json           # Postgres -> builder JSON
    python scripts/kg.py cypher    data/sample_graph.json > graph.cypher   # -> Neo4j

The JSON format is the one the visual builder (builder/index.html) exports:
    {"nodes": [{"id", "label", "subtype", "props": {...}}],
     "edges": [{"id", "type", "from", "to", "props": {...}}]}

Database connection: env var KG_DSN (default postgresql://kg:kg@localhost:5432/kg).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ONTOLOGY_PATH = ROOT / "ontology" / "ontology.json"
SCHEMA_PATH = ROOT / "db" / "schema.sql"
DSN = os.environ.get("KG_DSN", "postgresql://kg:kg@localhost:5432/kg")
MODEL_ID = "Qwen/Qwen3-Embedding-0.6B"
MODEL_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
EMBEDDING_DIM = 1024
QUERY_INSTRUCTION = "Given a kindergarten practice question, retrieve relevant cases and supporting information."


def load_json(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


ONTOLOGY = load_json(ONTOLOGY_PATH)


# --------------------------------------------------------------------- validate
def validate(graph: dict) -> list[str]:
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
        if n.get("subtype") and n["subtype"] not in spec["subtypes"]:
            errors.append(f"{nid}: unknown subtype {n['subtype']!r} for {n['label']}")
        props = n.get("props", {})
        for p in spec["properties"]:
            if p.get("required") and not props.get(p["key"]):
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
        key = (rt, e["from"], e["to"])
        if key in seen:
            errors.append(f"edge {eid}: duplicate {key}")
        seen.add(key)
    return errors


def node_content(n: dict) -> str:
    """Flatten a node into one text block: used for full-text and embeddings."""
    spec = ONTOLOGY["labels"][n["label"]]
    parts = [f"[{spec['zh']}/{n['label']}" + (f"/{n['subtype']}" if n.get("subtype") else "") + "]"]
    for p in spec["properties"]:
        v = n.get("props", {}).get(p["key"])
        if v in (None, "", []):
            continue
        if isinstance(v, list):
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
        cur.execute(
            """INSERT INTO kg_rel_type (rel_type, zh, meaning, from_labels, to_labels, same_label, properties)
               VALUES (%s,%s,%s,%s,%s,%s,%s)
               ON CONFLICT (rel_type) DO UPDATE SET zh=EXCLUDED.zh, meaning=EXCLUDED.meaning,
                   from_labels=EXCLUDED.from_labels, to_labels=EXCLUDED.to_labels,
                   same_label=EXCLUDED.same_label, properties=EXCLUDED.properties""",
            (rt, s["zh"], s["meaning"], s["from"], s["to"], bool(s.get("sameLabel")),
             json.dumps(s["properties"], ensure_ascii=False)))


def cmd_init(_args) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
        register_ontology(cur)
    print("schema created, ontology registered")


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
        for n in graph["nodes"]:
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
    print(f"loaded {len(graph['nodes'])} nodes, {len(graph['edges'])} edges")


def load_model():
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError:
        sys.exit("Embedding dependencies required: pip install -r requirements-embed.txt")
    # Keep the original weight precision on memory-constrained CPU servers.
    return SentenceTransformer(MODEL_ID, revision=MODEL_REVISION, device="cpu",
                               model_kwargs={"dtype": "auto"}, processor_kwargs={"padding_side": "left"})


def encode_vectors(model, texts: list[str]) -> list[str]:
    """Return pgvector text literals without requiring a Python pgvector adapter."""
    vectors = model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    result = []
    for vector in vectors:
        if len(vector) != EMBEDDING_DIM:
            raise ValueError(f"Expected {EMBEDDING_DIM} dimensions, got {len(vector)}")
        result.append(json.dumps(list(map(float, vector)), allow_nan=False))
    return result


def cmd_embed(_args) -> None:
    model = None
    total = 0
    with connect() as conn, conn.cursor() as cur:
        conn.autocommit = True  # don't hold a transaction open during model loading or inference
        while True:
            cur.execute("""SELECT id, COALESCE(content, name) FROM kg_node
                           WHERE embedding IS NULL ORDER BY id LIMIT 4""")
            rows = cur.fetchall()
            if not rows:
                break
            if model is None:
                model = load_model()
            vectors = encode_vectors(model, [text for _, text in rows])
            # A concurrent load may have changed the text while the model was running.
            with conn.transaction():
                cur.executemany(
                    """UPDATE kg_node SET embedding = %s::vector
                       WHERE id = %s AND embedding IS NULL AND COALESCE(content, name) = %s""",
                    [(v, nid, text) for v, (nid, text) in zip(vectors, rows, strict=True)])
                total += cur.rowcount
    print(f"embedded {total} nodes")


def cmd_search(args) -> None:
    query = f"Instruct: {QUERY_INSTRUCTION}\nQuery: {args.query}"
    vector, = encode_vectors(load_model(), [query])
    with connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT id, name, 1 - (embedding <=> %(q)s::vector) AS score
                       FROM kg_node WHERE embedding IS NOT NULL
                       ORDER BY embedding <=> %(q)s::vector LIMIT 5""", {"q": vector})
        for nid, name, score in cur:
            print(f"{score:.4f}\t{nid}\t{name}")


def cmd_export(args) -> None:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, label, subtype, props FROM kg_node ORDER BY label, id")
        nodes = [{"id": i, "label": l, "subtype": s, "props": p} for i, l, s, p in cur.fetchall()]
        cur.execute("SELECT id, type, src, dst, props FROM kg_edge ORDER BY id")
        edges = [{"id": i, "type": t, "from": s, "to": d, "props": p} for i, t, s, d, p in cur.fetchall()]
    Path(args.file).write_text(json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False, indent=1),
                               encoding="utf-8")
    print(f"exported {len(nodes)} nodes, {len(edges)} edges to {args.file}")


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
        props = {"id": n["id"], "subtype": n.get("subtype"), **n.get("props", {})}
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
    p = sub.add_parser("validate", help="check a graph JSON against the ontology")
    p.add_argument("file")
    p = sub.add_parser("load", help="load a graph JSON into Postgres (upsert)")
    p.add_argument("file")
    p.add_argument("--replace", action="store_true", help="delete existing graph first")
    p.add_argument("--force", action="store_true", help="load even with validation errors")
    sub.add_parser("embed", help="fill missing node embeddings with local Qwen3")
    p = sub.add_parser("search", help="show the five closest nodes by cosine similarity")
    p.add_argument("query")
    p = sub.add_parser("export", help="export Postgres graph to JSON")
    p.add_argument("file")
    p = sub.add_parser("cypher", help="convert graph JSON to Neo4j Cypher")
    p.add_argument("file")
    args = ap.parse_args()

    if args.cmd == "validate":
        errors = validate(load_json(args.file))
        print("\n".join(errors) if errors else "OK – graph matches the ontology")
        sys.exit(1 if errors else 0)
    elif args.cmd == "cypher":
        sys.stdout.write(to_cypher(load_json(args.file)))
    else:
        {"init": cmd_init, "load": cmd_load, "export": cmd_export,
         "embed": cmd_embed, "search": cmd_search}[args.cmd](args)


if __name__ == "__main__":
    main()
