-- Optional. Run as the owner in ONE verified database. Pin scope separately.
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

-- Deliberately narrower than reviews.FIELDS. Never use content, embedding,
-- free-form objects, media, staff fields or a fallback for unknown labels.
CREATE OR REPLACE VIEW public.kg_ai_source WITH (security_barrier=true) AS
WITH allowed(label, keys) AS (VALUES
    ('Case', ARRAY['case_format','purpose','age_group','domain','summary_reflection','maturity']),
    ('Activity', ARRAY['category','organization','question','content']),
    ('Resource', ARRAY['description','specs','age_suitability','safety_notes','tags']),
    ('Philosophy', ARRAY['statement','explanation','do','dont']),
    ('TheorySupport', ARRAY['key_points','tags']),
    ('GuidingPrinciple', ARRAY['level','requirement','strength','check_method'])
), projected AS (
    SELECT n.id, n.label, n.name, concat_ws(E'\n', n.name, p.details) AS body,
           coalesce(p.fields, '{}'::jsonb) ||
           CASE WHEN n.label = 'Resource' AND jsonb_typeof(n.props->'is_community') = 'boolean'
                THEN jsonb_build_object('is_community', n.props->'is_community')
                ELSE '{}'::jsonb END AS fields
    FROM public.kg_node n JOIN allowed a ON a.label = n.label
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
       sha256(convert_to('v1:' || p.body, 'UTF8')) AS fingerprint, p.fields
FROM projected p CROSS JOIN public.kg_ai_scope s
WHERE char_length(p.body) <= 4096
  AND regexp_replace(normalize(p.id || E'\n' || p.body, NFKC) COLLATE "C",
                     U&'[[:space:]\200B-\200D\FEFF]', '', 'g')
      !~* '(://|@|www\.|姓名|身份证|住址|家庭地址|电话|手机号|微信|联系(人|方式)|[一-龥]((?<!位)老师|爸爸|妈妈|小朋友)|[0-9]([.+-]*[0-9]){10})';

REVOKE ALL ON public.kg_ai_source, public.kg_ai_scope, public.kg_ai_withheld, public.kg_ai_vector FROM PUBLIC;

CREATE OR REPLACE VIEW public.kg_ai_current WITH (security_barrier=true) AS
SELECT s.scope, s.id, s.label, s.name, s.body, v.embedding, s.fields
FROM public.kg_ai_source s LEFT JOIN public.kg_ai_vector v USING (id, fingerprint);

REVOKE ALL ON public.kg_ai_current FROM PUBLIC;
