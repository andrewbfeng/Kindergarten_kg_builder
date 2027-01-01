-- Optional Builder UI. Apply as owner after ai_search.sql, in the pinned database only.
CREATE OR REPLACE VIEW public.kg_ai_status WITH (security_barrier=true) AS
SELECT b.scope, n.id, n.label, n.name, c.subtype, c.fields, a.audience,
       a.revision::text AS revision,
       CASE WHEN w.id IS NOT NULL THEN 'withheld'
            WHEN c.id IS NULL OR (a.scope IS NOT NULL AND a.scope<>b.scope) THEN 'restricted'
            WHEN a.audience='internal' THEN 'internal'
            WHEN v.id IS NULL THEN 'keyword' ELSE 'ready' END AS status,
       coalesce((SELECT jsonb_agg(jsonb_build_array(e.type,e.dst) ORDER BY e.type,e.dst)
                 FROM public.kg_edge e WHERE e.src=n.id), '[]') AS links,
       CASE WHEN w.id IS NULL AND a.scope IS NOT NULL AND a.scope<>b.scope
            THEN '[{"code":"scope","field":"node"}]'::jsonb
            ELSE coalesce(d.checks,'[{"code":"format","field":"node"}]') END AS checks,
       CASE WHEN d.checks='[{"code":"human","field":"node"}]' AND a.audience='internal'
                 AND to_regclass('public.kg_ai_edge_access') IS NOT NULL
            THEN d.roles ELSE ARRAY[]::text[] END AS role_options,
       CASE WHEN c.subtype='Human' THEN c.name END AS shared_role,
       coalesce(a.audience='internal' AND public.kg_ai_reviewable(d.checks)
                AND to_regclass('public.kg_ai_edge_access') IS NOT NULL, false) AS manual_review
FROM public.kg_node n CROSS JOIN public.kg_ai_binding b
JOIN public.kg_ai_access a ON a.id=n.id
LEFT JOIN public.kg_ai_screen d ON d.id=n.id
LEFT JOIN public.kg_ai_candidate c ON c.id=n.id AND c.scope=b.scope AND (a.scope IS NULL OR a.scope=b.scope)
LEFT JOIN public.kg_ai_withheld w ON w.id=n.id
LEFT JOIN public.kg_ai_vector v ON v.id=n.id AND v.fingerprint=c.fingerprint;
REVOKE ALL ON public.kg_ai_status FROM PUBLIC;

-- Keep pending text out of status lists, even on older Web servers.
CREATE OR REPLACE VIEW public.kg_ai_preview WITH (security_barrier=true) AS
SELECT s.scope,s.id,s.revision,d.name,d.label,d.subtype,d.fields,a.privacy_hint AS hint
FROM public.kg_ai_status s JOIN public.kg_ai_screen d USING (id)
JOIN public.kg_ai_access a USING (id)
WHERE s.manual_review OR (s.status='internal' AND to_regclass('public.kg_ai_edge_access') IS NOT NULL);
REVOKE ALL ON public.kg_ai_preview FROM PUBLIC;

-- Reserve a version before network I/O. A crash leaves a manual review,
-- never a batch-eligible node. A stale answer cannot follow an edit or grant.
CREATE OR REPLACE FUNCTION public.kg_ai_note(target_scope text, node_id text, expected text, hint text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE next_revision text;
BEGIN
    UPDATE public.kg_ai_access a SET privacy_hint=kg_ai_note.hint, revision=gen_random_uuid()
    FROM public.kg_ai_preview p
    WHERE p.scope=target_scope AND p.id=node_id AND a.id=p.id AND a.audience='internal'
      AND p.revision=expected AND a.revision::text=expected
      AND (kg_ai_note.hint='pending' OR (kg_ai_note.hint IS NOT NULL AND a.privacy_hint='pending'))
    RETURNING a.revision::text INTO next_revision;
    RETURN next_revision;
END $$;
REVOKE ALL ON FUNCTION public.kg_ai_note(text,text,text,text) FROM PUBLIC;

-- The web role can change only reviewed versions. No direct writes, no public grants.
CREATE OR REPLACE FUNCTION public.kg_ai_share(target_scope text, target text, selection jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    changed integer;
    approval uuid := gen_random_uuid();
    custom_role boolean := target IN ('role_text','role_reviewed');
    issue text;
BEGIN
    IF custom_role AND jsonb_array_length(selection)=1 THEN
        IF jsonb_typeof(selection->0->'role') IS DISTINCT FROM 'string' THEN
            RAISE EXCEPTION 'Invalid role title' USING ERRCODE='P0059', DETAIL='empty';
        END IF;
        issue := public.kg_ai_role_issue(selection->0->>'role');
        IF issue IS NOT NULL AND NOT (target='role_reviewed' AND issue='person') THEN
            RAISE EXCEPTION 'Invalid role title' USING ERRCODE='P0059', DETAIL=issue;
        END IF;
    END IF;
    -- Revoking only removes access. Do not rescan the graph for publication eligibility.
    IF target='internal' THEN
        UPDATE public.kg_ai_access a
           SET audience='internal', scope=NULL, revision=gen_random_uuid(),
               privacy_hint=NULL, reviewed_revision=NULL, teaching_reviewed=false, role_name=NULL
          FROM jsonb_to_recordset(selection) r(id text, revision text)
          JOIN public.kg_node n ON n.id=r.id
          JOIN public.kg_ai_binding b ON b.scope=target_scope
         WHERE a.id=r.id AND a.revision::text=r.revision
           AND a.scope=b.scope AND a.audience<>'internal';
    ELSE
        UPDATE public.kg_ai_access a
           SET audience=CASE WHEN custom_role OR target IN ('role','reviewed') THEN 'agent' ELSE target END,
               scope=CASE WHEN custom_role OR target IN ('agent','role','reviewed') THEN target_scope END,
               revision=CASE WHEN custom_role OR target='reviewed' THEN approval ELSE gen_random_uuid() END,
               privacy_hint=NULL, reviewed_revision=CASE WHEN custom_role OR target='reviewed' THEN approval END,
               teaching_reviewed=(target IN ('agent','reviewed','role_reviewed')),
               role_name=CASE WHEN custom_role OR target='role' THEN r.role END
          FROM jsonb_to_recordset(selection) r(id text, revision text, role text)
          JOIN public.kg_ai_status s ON s.id=r.id AND s.scope=target_scope
         WHERE a.id=r.id AND a.revision::text=r.revision
           AND (a.scope IS NULL OR a.scope=target_scope)
           AND ((target='agent' AND s.status='internal')
                OR (target='reviewed' AND jsonb_array_length(selection)=1 AND s.manual_review)
                OR (custom_role AND jsonb_array_length(selection)=1 AND cardinality(s.role_options)>0
                    AND (target='role_text' OR issue='person'))
                OR (target='role' AND jsonb_array_length(selection)=1 AND r.role=ANY(s.role_options)));
    END IF;
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed=0 OR changed<>jsonb_array_length(selection) THEN
        RAISE EXCEPTION 'Sharing selection changed' USING ERRCODE='P0058';
    END IF;
    RETURN changed;
END $$;
REVOKE ALL ON FUNCTION public.kg_ai_share(text,text,jsonb) FROM PUBLIC;
