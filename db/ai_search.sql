-- Required for MCP reads (even without hybrid search). Run as the owner in ONE verified database. Pin scope separately.
CREATE TABLE IF NOT EXISTS public.kg_ai_scope (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    scope text NOT NULL CHECK (scope IN ('demo', 'live'))
);

-- An administrator can withdraw a node from Agent search without deleting it.
CREATE TABLE IF NOT EXISTS public.kg_ai_withheld (id text PRIMARY KEY);

-- No FK: the existing graph import uses TRUNCATE. The serving view below
-- requires a live, visible source and the exact current input fingerprint.
CREATE TABLE IF NOT EXISTS public.kg_ai_vector (
    id text PRIMARY KEY,
    fingerprint bytea NOT NULL,
    embedding vector(1024) NOT NULL
);

-- Keep AI approval separate from graph edits and website embeddings. Old graphs
-- start internal too. Never regenerate versions just because DDL is rerun.
CREATE TABLE IF NOT EXISTS public.kg_ai_access (
    id text PRIMARY KEY,
    revision uuid NOT NULL DEFAULT gen_random_uuid(),
    audience text NOT NULL DEFAULT 'internal' CHECK (audience IN ('internal','agent','public')),
    scope text CHECK (scope IN ('demo','live')),
    CHECK ((audience = 'internal') = (scope IS NULL))
);
REVOKE ALL ON public.kg_ai_access FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.kg_reset_ai_access() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' AND TG_TABLE_NAME = 'kg_node' THEN
        DELETE FROM public.kg_ai_access;
        RETURN NULL;
    END IF;
    IF TG_TABLE_NAME = 'kg_edge' THEN
        IF TG_OP = 'UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN
            RETURN NULL;
        END IF;
        -- The source approval includes its outgoing relationships.
        UPDATE public.kg_ai_access SET audience='internal', scope=NULL, revision=gen_random_uuid()
        WHERE TG_OP = 'TRUNCATE' OR id IN (OLD.src, NEW.src);
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' AND
       (OLD.id, OLD.label, OLD.subtype, OLD.name, OLD.props, OLD.content, OLD.created_by)
       IS NOT DISTINCT FROM
       (NEW.id, NEW.label, NEW.subtype, NEW.name, NEW.props, NEW.content, NEW.created_by) THEN
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        DELETE FROM public.kg_ai_access WHERE id=OLD.id;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        INSERT INTO public.kg_ai_access(id) VALUES (NEW.id);
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION public.kg_reset_ai_access() FROM PUBLIC;

DROP TRIGGER IF EXISTS kg_node_ai_access ON public.kg_node;
CREATE TRIGGER kg_node_ai_access AFTER INSERT OR DELETE OR UPDATE OF
    id, label, subtype, name, props, content, created_by ON public.kg_node
    FOR EACH ROW EXECUTE FUNCTION public.kg_reset_ai_access();
DROP TRIGGER IF EXISTS kg_node_ai_clear ON public.kg_node;
CREATE TRIGGER kg_node_ai_clear AFTER TRUNCATE ON public.kg_node
    FOR EACH STATEMENT EXECUTE FUNCTION public.kg_reset_ai_access();

-- Never downgrade the independent approvals installed by ai_relationships.sql.
DO $$
BEGIN
    IF to_regclass('public.kg_ai_edge_access') IS NULL THEN
        DROP TRIGGER IF EXISTS kg_edge_ai_access ON public.kg_edge;
        CREATE TRIGGER kg_edge_ai_access AFTER INSERT OR DELETE OR UPDATE ON public.kg_edge
            FOR EACH ROW EXECUTE FUNCTION public.kg_reset_ai_access();
        DROP TRIGGER IF EXISTS kg_edge_ai_clear ON public.kg_edge;
        CREATE TRIGGER kg_edge_ai_clear AFTER TRUNCATE ON public.kg_edge
            FOR EACH STATEMENT EXECUTE FUNCTION public.kg_reset_ai_access();
    END IF;
END $$;

INSERT INTO public.kg_ai_access(id) SELECT id FROM public.kg_node ON CONFLICT DO NOTHING;

-- Deliberately narrower than reviews.FIELDS. Never use content, embedding,
-- free-form objects, media, staff fields or a fallback for unknown labels.
CREATE OR REPLACE VIEW public.kg_ai_candidate WITH (security_barrier=true) AS
WITH allowed(label, keys) AS (VALUES
    ('Case', ARRAY['case_format','purpose','age_group','domain','summary_reflection','maturity']),
    ('Activity', ARRAY['category','organization','question','content']),
    ('Resource', ARRAY['description','specs','age_suitability','safety_notes','tags']),
    ('Philosophy', ARRAY['statement','explanation','do','dont']),
    ('TheorySupport', ARRAY['key_points','tags']),
    ('GuidingPrinciple', ARRAY['level','requirement','strength','check_method'])
), projected AS (
    SELECT n.id, n.label, n.name,
           CASE WHEN l.subtypes ? n.subtype THEN n.subtype END AS subtype,
           concat_ws(E'\n', n.name, p.details) AS body,
           coalesce(p.fields, '{}'::jsonb) ||
           CASE WHEN n.label = 'Resource' AND jsonb_typeof(n.props->'is_community') = 'boolean'
                THEN jsonb_build_object('is_community', n.props->'is_community')
                ELSE '{}'::jsonb END AS fields
    FROM public.kg_node n JOIN allowed a ON a.label = n.label
    JOIN public.kg_label l ON l.label=n.label
    CROSS JOIN LATERAL (
        SELECT string_agg(f.value #>> '{}', E'\n' ORDER BY f.key) AS details,
               jsonb_object_agg(f.key, f.value) AS fields,
               bool_and(jsonb_typeof(f.value) = 'string' OR
                        (jsonb_typeof(f.value) = 'array' AND
                         NOT jsonb_path_exists(f.value, '$[*] ? (@.type() != "string")'))) AS valid
        FROM jsonb_each(CASE WHEN jsonb_typeof(n.props) = 'object' THEN n.props END) f
        WHERE f.key = ANY(a.keys)
    ) p
    WHERE jsonb_typeof(n.props) = 'object' AND p.valid IS NOT FALSE AND btrim(n.name) <> ''
      AND n.subtype IS DISTINCT FROM 'Human'
      AND NOT EXISTS (SELECT FROM public.kg_ai_withheld w WHERE w.id = n.id)
)
SELECT s.scope, p.id, p.label, p.name, p.body,
       sha256(convert_to('v1:' || p.body, 'UTF8')) AS fingerprint, p.fields, p.subtype
FROM projected p CROSS JOIN public.kg_ai_scope s
WHERE char_length(p.body) <= 4096
  AND regexp_replace(normalize(p.id || E'\n' || p.body, NFKC) COLLATE "C",
                     U&'[[:space:]\200B-\200D\FEFF]', '', 'g')
      !~* '(://|@|www\.|姓名|身份证|住址|家庭地址|电话|手机号|微信|联系(人|方式)|[一-龥]((?<!位)老师|爸爸|妈妈|小朋友)|[0-9]([.+-]*[0-9]){10})';

REVOKE ALL ON public.kg_ai_candidate FROM PUBLIC;

CREATE OR REPLACE VIEW public.kg_ai_source WITH (security_barrier=true) AS
SELECT c.* FROM public.kg_ai_candidate c
JOIN public.kg_ai_access a USING (id, scope)
WHERE a.audience IN ('agent','public');

REVOKE ALL ON public.kg_ai_source, public.kg_ai_scope, public.kg_ai_withheld, public.kg_ai_vector FROM PUBLIC;

CREATE OR REPLACE VIEW public.kg_ai_current WITH (security_barrier=true) AS
SELECT s.scope, s.id, s.label, s.name, s.body, v.embedding, s.fields, s.subtype
FROM public.kg_ai_source s LEFT JOIN public.kg_ai_vector v USING (id, fingerprint);

REVOKE ALL ON public.kg_ai_current FROM PUBLIC;

-- Check both ends even when callers already know an ID. Never expose edge props.
-- Never downgrade the independent approvals installed by ai_relationships.sql.
DO $$
BEGIN
    IF to_regclass('public.kg_ai_edge_access') IS NULL THEN
        CREATE OR REPLACE VIEW public.kg_ai_link WITH (security_barrier=true) AS
        -- Compute the filtered projection once per traversal, not once per matching edge.
        WITH visible AS MATERIALIZED (SELECT scope, id, name, label, fields FROM public.kg_ai_source)
        SELECT e.id, e.type, e.src, s.name AS src_name, s.label AS src_label,
               e.dst, d.name AS dst_name, d.label AS dst_label, d.fields AS dst_fields, d.scope
        FROM public.kg_edge e
        JOIN visible s ON s.id=e.src
        JOIN visible d ON d.id=e.dst;
    END IF;
END $$;

REVOKE ALL ON public.kg_ai_link FROM PUBLIC;

-- New processes require this migration even if a legacy scope was already pinned.
CREATE OR REPLACE VIEW public.kg_ai_binding AS SELECT scope FROM public.kg_ai_scope;
REVOKE ALL ON public.kg_ai_binding FROM PUBLIC;
