-- Optional Builder UI. Apply as owner after ai_search.sql, in the pinned database only.
CREATE OR REPLACE VIEW public.kg_ai_status WITH (security_barrier=true) AS
SELECT b.scope, n.id, n.label, n.name, c.subtype, c.fields, a.audience,
       a.revision::text AS revision,
       CASE WHEN w.id IS NOT NULL THEN 'withheld'
            WHEN c.id IS NULL OR (a.scope IS NOT NULL AND a.scope<>b.scope) THEN 'restricted'
            WHEN a.audience='internal' THEN 'internal'
            WHEN v.id IS NULL THEN 'keyword' ELSE 'ready' END AS status,
       coalesce((SELECT jsonb_agg(jsonb_build_array(e.type,e.dst) ORDER BY e.type,e.dst)
                 FROM public.kg_edge e WHERE e.src=n.id), '[]') AS links
FROM public.kg_node n CROSS JOIN public.kg_ai_binding b
JOIN public.kg_ai_access a ON a.id=n.id
LEFT JOIN public.kg_ai_candidate c ON c.id=n.id AND c.scope=b.scope
LEFT JOIN public.kg_ai_withheld w ON w.id=n.id
LEFT JOIN public.kg_ai_vector v ON v.id=n.id AND v.fingerprint=c.fingerprint;
REVOKE ALL ON public.kg_ai_status FROM PUBLIC;

-- The web role can change only reviewed versions. No direct writes, no public grants.
CREATE OR REPLACE FUNCTION public.kg_ai_share(target_scope text, target text, selection jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE changed integer;
BEGIN
    UPDATE public.kg_ai_access a
       SET audience=target, scope=CASE WHEN target='agent' THEN target_scope END,
           revision=gen_random_uuid()
      FROM jsonb_to_recordset(selection) r(id text, revision text)
      JOIN public.kg_ai_status s ON s.id=r.id AND s.scope=target_scope
     WHERE a.id=r.id AND a.revision::text=r.revision
       AND (a.scope IS NULL OR a.scope=target_scope)
       AND ((target='agent' AND s.status='internal')
            OR (target='internal' AND a.audience<>'internal'));
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed=0 OR changed<>jsonb_array_length(selection) THEN
        RAISE EXCEPTION 'Sharing selection changed' USING ERRCODE='P0058';
    END IF;
    RETURN changed;
END $$;
REVOKE ALL ON FUNCTION public.kg_ai_share(text,text,jsonb) FROM PUBLIC;
