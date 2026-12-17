-- Example queries (Postgres) with their Neo4j Cypher equivalent.

-- 1. Everything a case needs: resources, principles, philosophy, theory
--    Cypher: MATCH (c:Case {id:'cs-nap'})-[r]->(x) RETURN type(r), labels(x), x.name
SELECT type, dst_label, dst_name, props FROM kg_triple WHERE src = 'cs-nap' ORDER BY type;

-- 2. Which cases depend on a resource (impact if the nap room is being renovated)
--    Cypher: MATCH (c:Case)-[:USES_RESOURCE]->(r:Resource {id:'rs-nap-room'}) RETURN c.name
SELECT src_name FROM kg_triple WHERE type = 'USES_RESOURCE' AND dst = 'rs-nap-room';

-- 3. Cases governed by a principle, including all its clauses (PART_OF)
--    Cypher: MATCH (c:Case)-[:GOVERNED_BY]->(g)-[:PART_OF*0..]->(:GuidingPrinciple {id:'gp-guide'}) RETURN DISTINCT c.name
WITH RECURSIVE parts(id) AS (
    SELECT 'gp-guide'::text
    UNION SELECT e.src FROM kg_edge e JOIN parts p ON e.dst = p.id WHERE e.type = 'PART_OF')
SELECT DISTINCT t.src_name FROM kg_triple t JOIN parts p ON t.dst = p.id WHERE t.type = 'GOVERNED_BY';

-- 4. Cases still missing links (use in review meetings)
SELECT * FROM kg_case_gaps WHERE no_resource OR no_principle OR no_philosophy OR no_theory;

-- 5. Filter on properties: best-practice cases for 小班 in the 健康 domain
--    Cypher: MATCH (c:Case) WHERE c.maturity='最佳实践' AND '小班 3-4' IN c.age_group RETURN c.name
SELECT name FROM kg_node
WHERE label = 'Case' AND props @> '{"maturity":"最佳实践","age_group":["小班 3-4"],"domain":["健康"]}';

-- 6. 2-hop neighbourhood (what the visualizer shows when you focus a node)
SELECT n.label, n.name, h.hops FROM kg_neighbourhood('cs-nap', 2) h JOIN kg_node n ON n.id = h.node_id ORDER BY h.hops;

-- 7. Semantic search + graph expansion (GraphRAG), once embeddings are filled.
--    :q is the instructed query vector from scripts/kg.py search (Qwen3-Embedding-0.6B)
-- SELECT n.id, n.name, 1 - (n.embedding <=> :q) AS score
-- FROM kg_node n WHERE n.embedding IS NOT NULL ORDER BY n.embedding <=> :q LIMIT 5;

-- 8. Activities for each case in teaching order, with records and representations in JSONB.
SELECT c.name AS case_name, c.subtype AS case_subtype, c.props->>'case_format' AS case_format,
       e.props->>'sequence' AS activity_order, a.name AS activity_name, a.props AS activity_details
FROM kg_edge e JOIN kg_node c ON c.id = e.src JOIN kg_node a ON a.id = e.dst
WHERE e.type = 'HAS_ACTIVITY'
ORDER BY c.id, CASE WHEN e.props->>'sequence' ~ '^[0-9]{1,9}$' THEN (e.props->>'sequence')::int END, a.id;
