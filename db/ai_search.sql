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
-- Old approvals cannot start serving text that only passes a newer rule.
ALTER TABLE public.kg_ai_access ADD COLUMN IF NOT EXISTS teaching_reviewed boolean NOT NULL DEFAULT false;
ALTER TABLE public.kg_ai_access ADD COLUMN IF NOT EXISTS role_name text;
-- Only a new, individual decision may acknowledge a name warning.
ALTER TABLE public.kg_ai_access ADD COLUMN IF NOT EXISTS reviewed_revision uuid;
ALTER TABLE public.kg_ai_access ADD COLUMN IF NOT EXISTS privacy_hint text
    CHECK (privacy_hint IN ('pending','clear','identity','context','uncertain','unavailable'));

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
-- Pure helpers. Never include matched text in diagnostic results.
CREATE OR REPLACE FUNCTION public.kg_ai_risk(value text, teaching boolean)
RETURNS text LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE clean text;
BEGIN
    IF teaching THEN
        -- Match complete phrases before whitespace removal, never across fields.
        value := regexp_replace(value, '引导小朋友(?=观察|体验|参与|探索|讨论|尝试|思考)', '引导幼儿', 'g');
        value := regexp_replace(value, '请老师(?=准备|协助|示范|指导|记录)', '请教师', 'g');
    END IF;
    clean := regexp_replace(normalize(value, NFKC) COLLATE "C", U&'[[:space:]\200B-\200D\FEFF]', '', 'g');
    RETURN CASE
        WHEN clean COLLATE "C" ~* '(://|@|www\.)' THEN 'link'
        WHEN clean COLLATE "C" ~ '(姓名|身份证|住址|家庭地址|电话|手机号|微信|联系(人|方式)|[0-9]([.+-]*[0-9]){10})' THEN 'contact'
        WHEN clean COLLATE "C" ~ '[一-龥]((?<!位)老师|爸爸|妈妈|小朋友)' THEN 'person'
    END;
END $$;

CREATE OR REPLACE FUNCTION public.kg_ai_checks(node_id text, title text, body text, fields jsonb, reviewed boolean)
RETURNS jsonb LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
    issues jsonb := '[]';
    combined text := node_id || E'\n' || body;
    risk text;
    reason text;
    item record;
BEGIN
    IF btrim(title) = '' THEN
        issues := issues || '{"code":"empty","field":"name"}'::jsonb;
    END IF;
    IF char_length(body) > 4096 THEN
        issues := issues || '{"code":"length","field":"body"}'::jsonb;
    END IF;
    risk := public.kg_ai_risk(combined, true);
    FOR item IN SELECT * FROM jsonb_each(fields || jsonb_build_object('id',node_id,'name',title))
    LOOP
        IF jsonb_typeof(item.value) <> 'string' AND
           (jsonb_typeof(item.value) <> 'array' OR
            jsonb_path_exists(item.value, '$[*] ? (@.type() != "string")')) THEN
            issues := issues || jsonb_build_object('code','format','field',item.key);
        ELSIF risk IS NOT NULL THEN
            reason := public.kg_ai_risk(item.value #>> '{}', true);
            IF reason IS NOT NULL THEN
                issues := issues || jsonb_build_object('code',reason,'field',item.key);
            END IF;
        END IF;
    END LOOP;
    -- Also catch contacts split across otherwise innocuous fields.
    IF risk IS NOT NULL AND NOT issues @> jsonb_build_array(jsonb_build_object('code',risk)) THEN
        issues := issues || jsonb_build_object('code',risk,'field','body');
    ELSIF issues='[]' AND NOT reviewed AND public.kg_ai_risk(combined, false) IS NOT NULL THEN
        issues := '[{"code":"review","field":"node"}]';
    END IF;
    RETURN issues;
END $$;

CREATE OR REPLACE FUNCTION public.kg_ai_reviewable(issues jsonb)
RETURNS boolean LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = pg_catalog AS $$
    SELECT issues <> '[]' AND NOT EXISTS (
        SELECT FROM jsonb_array_elements(issues) item WHERE coalesce(item->>'code','') NOT IN ('person','privacy')
    )
$$;

-- Diagnostics contain only fixed codes and one-based positions in the original title.
-- NFKC can expand a character (e.g. an ellipsis), so locate symbols before expansion.
CREATE OR REPLACE FUNCTION public.kg_ai_role_issue(title text)
RETURNS text LANGUAGE plpgsql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog AS $$
DECLARE
    clean text;
    compact text;
    digits integer;
    allowed constant text := '^[一-龥a-zA-Z0-9 ()、,·&/“”‘’「」『』【】〔〕《》〈〉。.:;!?—"''-]+$';
BEGIN
    IF char_length(title)>80 THEN RETURN 'length'; END IF;
    IF title ~ E'[\\r\\n]' THEN RETURN 'line'; END IF;
    clean := normalize(title, NFKC);
    compact := regexp_replace(clean COLLATE "C", '[^一-龥a-zA-Z0-9]', '', 'g');
    digits := char_length(regexp_replace(compact COLLATE "C", '[^0-9]', '', 'g'));
    IF clean LIKE '%@%' THEN RETURN 'email'; END IF;
    IF clean COLLATE "C" ~* '(://|www[.。]|[a-z0-9][.。][a-z]{2})' THEN RETURN 'link'; END IF;
    IF digits >= 15 OR compact LIKE '%身份证%' THEN RETURN 'identity'; END IF;
    IF digits >= 7 THEN RETURN 'phone'; END IF;
    IF digits >= 5 THEN RETURN 'digits'; END IF;
    IF public.kg_ai_risk(compact, false)='contact' THEN RETURN 'contact'; END IF;
    IF clean COLLATE "C" !~ allowed THEN
        FOR i IN 1..char_length(title) LOOP
            IF normalize(substr(title,i,1), NFKC) COLLATE "C" !~ allowed THEN
                RETURN 'symbol:' || i;
            END IF;
        END LOOP;
        RETURN 'symbol';
    END IF;
    IF clean COLLATE "C" !~ '[一-龥a-zA-Z]' THEN RETURN 'empty'; END IF;
    -- Ignore newly supported quotation marks around names, without changing
    -- how existing approved titles with parentheses are read.
    RETURN public.kg_ai_risk(translate(clean, '“”‘’「」『』【】〔〕《》〈〉"''', ''), false);
END $$;

CREATE OR REPLACE FUNCTION public.kg_ai_role_safe(title text)
RETURNS boolean LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE SET search_path = pg_catalog AS $$
    SELECT public.kg_ai_role_issue(title) IS NULL
$$;

CREATE OR REPLACE VIEW public.kg_ai_screen WITH (security_barrier=true) AS
WITH allowed(label, keys) AS (VALUES
    ('Case', ARRAY['case_format','purpose','age_group','domain','summary_reflection','maturity']),
    ('Activity', ARRAY['category','organization','question','content']),
    ('Resource', ARRAY['description','specs','age_suitability','safety_notes','tags']),
    ('Philosophy', ARRAY['statement','explanation','do','dont']),
    ('TheorySupport', ARRAY['key_points','tags']),
    ('GuidingPrinciple', ARRAY['level','requirement','strength','check_method'])
), projected AS (
    SELECT n.id, n.label, n.name, n.subtype='Human' AS human,
           CASE WHEN l.subtypes ? n.subtype THEN n.subtype END AS subtype,
           jsonb_typeof(n.props)='object' AS valid, coalesce(p.fields,'{}') AS checked_fields,
           concat_ws(E'\n', n.name, p.details) AS body,
           coalesce(p.fields, '{}'::jsonb) ||
           CASE WHEN n.label = 'Resource' AND jsonb_typeof(n.props->'is_community') = 'boolean'
                THEN jsonb_build_object('is_community', n.props->'is_community')
                ELSE '{}'::jsonb END AS fields
    FROM public.kg_node n JOIN allowed a ON a.label = n.label
    JOIN public.kg_label l ON l.label=n.label
    CROSS JOIN LATERAL (
        SELECT string_agg(f.value #>> '{}', E'\n' ORDER BY f.key) AS details,
               jsonb_object_agg(f.key, f.value) AS fields
        FROM jsonb_each(CASE WHEN jsonb_typeof(n.props) = 'object' THEN n.props END) f
        WHERE f.key = ANY(a.keys)
           OR (n.label='Philosophy' AND n.subtype='DevelopmentGoal' AND f.key='domain'
               AND jsonb_typeof(f.value)='array'
               AND f.value <@ '["健康","语言","社会","科学","艺术"]'::jsonb)
    ) p
), reviewed AS (
    SELECT p.*, a.audience, a.teaching_reviewed, a.role_name, a.privacy_hint, a.reviewed_revision=a.revision AS acknowledged,
           CASE WHEN p.human AND p.label='Resource' AND p.subtype='Human'
                     AND p.id COLLATE "C" ~ '^rs-[a-zA-Z0-9_-]{1,125}$'
                     AND char_length(regexp_replace(p.id COLLATE "C",'[^0-9]','','g')) < 11
                THEN ARRAY['家长志愿者','社区志愿者','讲解员','领域专家','园内教师','保健人员','工作人员']
                ELSE ARRAY[]::text[] END AS roles
    FROM projected p JOIN public.kg_ai_access a USING (id)
), checked AS (
-- An anonymous role is a separate projection. Never reuse its original text,
-- private attributes or website vector, even when the original looks harmless.
SELECT p.id,p.label,CASE WHEN p.human THEN p.role_name ELSE p.name END AS name,
       CASE WHEN p.human THEN p.role_name ELSE p.body END AS body,
       CASE WHEN p.human THEN '{}'::jsonb ELSE p.fields END AS fields,p.subtype,
       CASE WHEN w.id IS NOT NULL THEN '[{"code":"withheld","field":"node"}]'::jsonb
            WHEN NOT p.valid THEN '[{"code":"format","field":"node"}]'::jsonb
            WHEN p.human AND cardinality(p.roles)=0 THEN '[{"code":"human_id","field":"id"}]'::jsonb
            WHEN p.human AND p.audience='agent' AND (p.role_name=ANY(p.roles)
                 OR (p.acknowledged AND (public.kg_ai_role_safe(p.role_name)
                     OR (p.teaching_reviewed AND public.kg_ai_role_issue(p.role_name)='person')))) THEN '[]'::jsonb
            WHEN p.human THEN '[{"code":"human","field":"node"}]'::jsonb
            ELSE public.kg_ai_checks(p.id,p.name,p.body,p.checked_fields,
                                     p.audience='internal' OR p.teaching_reviewed) END AS checks,
       p.roles, p.audience, p.acknowledged, p.privacy_hint
FROM reviewed p
LEFT JOIN public.kg_ai_withheld w USING (id)
)
SELECT id,label,name,body,fields,subtype,
       CASE WHEN audience='agent' AND acknowledged AND public.kg_ai_reviewable(checks)
            THEN '[]'::jsonb
            WHEN checks='[]' AND audience='internal' AND privacy_hint IS NOT NULL
            THEN '[{"code":"privacy","field":"node"}]'::jsonb
            ELSE checks END AS checks, roles
FROM checked;
REVOKE ALL ON public.kg_ai_screen FROM PUBLIC;

CREATE OR REPLACE VIEW public.kg_ai_candidate WITH (security_barrier=true) AS
SELECT s.scope, p.id, p.label, p.name, p.body,
       sha256(convert_to('v1:' || p.body, 'UTF8')) AS fingerprint, p.fields, p.subtype
FROM public.kg_ai_screen p CROSS JOIN public.kg_ai_scope s
WHERE p.checks='[]';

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
        JOIN visible d ON d.id=e.dst
        -- These relationships require a separate grant in ai_relationships.sql.
        WHERE e.type NOT IN ('RESPONDS_TO','SUPPORTS_GOAL','FULFILLS_VISION');
    END IF;
END $$;

REVOKE ALL ON public.kg_ai_link FROM PUBLIC;

-- New processes require this migration even if a legacy scope was already pinned.
CREATE OR REPLACE VIEW public.kg_ai_binding AS SELECT scope FROM public.kg_ai_scope;
REVOKE ALL ON public.kg_ai_binding FROM PUBLIC;
