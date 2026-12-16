-- =====================================================================
-- Kindergarten Knowledge Graph – PostgreSQL + pgvector schema
-- ---------------------------------------------------------------------
-- Design: a generic *property graph* stored in two tables (kg_node,
-- kg_edge). This mirrors Neo4j 1:1, so migrating later is mechanical:
--     kg_node.label    -> Neo4j node label      (:Case, :Resource …)
--     kg_node.subtype  -> second label / property
--     kg_node.props    -> node properties
--     kg_edge.type     -> relationship type     ([:USES_RESOURCE] …)
--     kg_edge.props    -> relationship properties
-- New node classes or relationship types only need a row in the
-- registry tables (kg_label / kg_rel_type) – no DDL change.
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- ---------- Ontology registry (filled from ontology/ontology.json) ----
CREATE TABLE IF NOT EXISTS kg_label (
    label        text PRIMARY KEY,               -- 'Case'
    zh           text,                           -- '案例'
    definition   text,
    subtypes     jsonb NOT NULL DEFAULT '{}',    -- {"DailyCare": "..."}
    properties   jsonb NOT NULL DEFAULT '[]'     -- property definitions
);

CREATE TABLE IF NOT EXISTS kg_rel_type (
    rel_type     text PRIMARY KEY,               -- 'USES_RESOURCE'
    zh           text,
    meaning      text,
    from_labels  text[] NOT NULL,
    to_labels    text[] NOT NULL,
    same_label   boolean NOT NULL DEFAULT false, -- PART_OF: both ends same label
    properties   jsonb NOT NULL DEFAULT '[]'
);

-- ---------- Nodes -----------------------------------------------------
-- Embedding dimension 1024 fits bge-m3 / multilingual-e5-large (good for
-- Chinese). Change it in one place if you pick another model.
CREATE TABLE IF NOT EXISTS kg_node (
    id           text PRIMARY KEY,               -- stable id, e.g. 'cs-nap'
    label        text NOT NULL REFERENCES kg_label(label),
    subtype      text,
    name         text NOT NULL,                  -- copy of props->>'name'
    props        jsonb NOT NULL DEFAULT '{}',
    content      text,                           -- flattened text used for embedding / search
    embedding    vector(1024),
    created_by   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS kg_node_label_idx   ON kg_node (label, subtype);
CREATE INDEX IF NOT EXISTS kg_node_props_idx   ON kg_node USING gin (props jsonb_path_ops);
CREATE INDEX IF NOT EXISTS kg_node_name_trgm   ON kg_node USING gin (name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS kg_node_embed_idx   ON kg_node USING hnsw (embedding vector_cosine_ops);

-- ---------- Edges -----------------------------------------------------
CREATE TABLE IF NOT EXISTS kg_edge (
    id           text PRIMARY KEY,
    type         text NOT NULL REFERENCES kg_rel_type(rel_type),
    src          text NOT NULL REFERENCES kg_node(id) ON DELETE CASCADE,
    dst          text NOT NULL REFERENCES kg_node(id) ON DELETE CASCADE,
    props        jsonb NOT NULL DEFAULT '{}',
    created_at   timestamptz NOT NULL DEFAULT now(),
    UNIQUE (type, src, dst)
);
CREATE INDEX IF NOT EXISTS kg_edge_src_idx ON kg_edge (src, type);
CREATE INDEX IF NOT EXISTS kg_edge_dst_idx ON kg_edge (dst, type);

-- ---------- Chunks (long documents: policy text, papers) --------------
-- One node can have many chunks; RAG searches chunks, then expands the
-- graph from the owning node.
CREATE TABLE IF NOT EXISTS kg_chunk (
    id           bigserial PRIMARY KEY,
    node_id      text NOT NULL REFERENCES kg_node(id) ON DELETE CASCADE,
    seq          int  NOT NULL,
    text         text NOT NULL,
    embedding    vector(1024),
    UNIQUE (node_id, seq)
);
CREATE INDEX IF NOT EXISTS kg_chunk_embed_idx ON kg_chunk USING hnsw (embedding vector_cosine_ops);

-- ---------- Integrity: edge endpoints must match the ontology ---------
CREATE OR REPLACE FUNCTION kg_check_edge() RETURNS trigger AS $$
DECLARE
    r  kg_rel_type%ROWTYPE;
    sl text;
    dl text;
BEGIN
    SELECT * INTO r  FROM kg_rel_type WHERE rel_type = NEW.type;
    SELECT label INTO sl FROM kg_node WHERE id = NEW.src;
    SELECT label INTO dl FROM kg_node WHERE id = NEW.dst;
    IF NOT (sl = ANY (r.from_labels)) OR NOT (dl = ANY (r.to_labels)) THEN
        RAISE EXCEPTION 'Edge % not allowed: (%)-[%]->(%)', NEW.id, sl, NEW.type, dl;
    END IF;
    IF r.same_label AND sl <> dl THEN
        RAISE EXCEPTION 'Edge % (%): both ends must have the same label, got % and %', NEW.id, NEW.type, sl, dl;
    END IF;
    IF NEW.src = NEW.dst THEN
        RAISE EXCEPTION 'Edge %: self-loop not allowed', NEW.id;
    END IF;
    RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS kg_edge_check ON kg_edge;
CREATE TRIGGER kg_edge_check BEFORE INSERT OR UPDATE ON kg_edge
    FOR EACH ROW EXECUTE FUNCTION kg_check_edge();

CREATE OR REPLACE FUNCTION kg_touch() RETURNS trigger AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS kg_node_touch ON kg_node;
CREATE TRIGGER kg_node_touch BEFORE UPDATE ON kg_node
    FOR EACH ROW EXECUTE FUNCTION kg_touch();

-- ---------- Handy views ------------------------------------------------
-- Every edge with readable endpoints – the "triple" view.
CREATE OR REPLACE VIEW kg_triple AS
SELECT e.id, s.label AS src_label, s.name AS src_name, e.type,
       d.label AS dst_label, d.name AS dst_name, e.props, e.src, e.dst
FROM kg_edge e JOIN kg_node s ON s.id = e.src JOIN kg_node d ON d.id = e.dst;

-- Quality check: cases missing one of the four required link kinds.
CREATE OR REPLACE VIEW kg_case_gaps AS
SELECT n.id, n.name,
       NOT EXISTS (SELECT 1 FROM kg_edge e WHERE e.src = n.id AND e.type = 'USES_RESOURCE') AS no_resource,
       NOT EXISTS (SELECT 1 FROM kg_edge e WHERE e.src = n.id AND e.type = 'GOVERNED_BY')   AS no_principle,
       NOT EXISTS (SELECT 1 FROM kg_edge e WHERE e.src = n.id AND e.type = 'ALIGNS_WITH')   AS no_philosophy,
       NOT EXISTS (SELECT 1 FROM kg_edge e WHERE e.src = n.id AND e.type = 'SUPPORTED_BY')  AS no_theory
FROM kg_node n
WHERE n.label = 'Case'
  AND NOT EXISTS (SELECT 1 FROM kg_edge c WHERE c.dst = n.id AND c.type = 'PART_OF'); -- skip container cases

-- N-hop neighbourhood of a node (both directions), like MATCH (n)-[*1..k]-(m)
CREATE OR REPLACE FUNCTION kg_neighbourhood(start_id text, max_hops int DEFAULT 2)
RETURNS TABLE (node_id text, hops int) AS $$
    WITH RECURSIVE walk(node_id, hops, path) AS (
        SELECT start_id, 0, ARRAY[start_id]
        UNION ALL
        SELECT CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END, w.hops + 1,
               w.path || CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END
        FROM walk w JOIN kg_edge e ON e.src = w.node_id OR e.dst = w.node_id
        WHERE w.hops < max_hops
          AND NOT (CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END) = ANY (w.path)
    )
    SELECT node_id, min(hops) FROM walk GROUP BY node_id;
$$ LANGUAGE sql STABLE;
