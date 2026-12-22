-- Install as owner in a single transaction after ai_search.sql and ai_sharing.sql.
-- Snapshot the previous serving view just once. A missing approval always fails closed.
LOCK TABLE public.kg_node, public.kg_edge, public.kg_ai_access, public.kg_ai_withheld,
           public.kg_ai_scope IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF (SELECT count(*) FROM public.kg_ai_binding) <> 1 THEN
        RAISE EXCEPTION 'Expected one bound graph';
    END IF;
    IF to_regclass('public.kg_ai_edge_access') IS NULL THEN
        CREATE TABLE public.kg_ai_edge_access (
            id text PRIMARY KEY,
            revision uuid NOT NULL DEFAULT gen_random_uuid(),
            scope text CHECK (scope IN ('demo','live')),
            src_revision uuid,
            dst_revision uuid
        );
        INSERT INTO public.kg_ai_edge_access(id,scope,src_revision,dst_revision)
        SELECT e.id, l.scope, s.revision, d.revision FROM public.kg_edge e
        LEFT JOIN public.kg_ai_link l ON l.id=e.id
        LEFT JOIN public.kg_ai_access s ON s.id=l.src
        LEFT JOIN public.kg_ai_access d ON d.id=l.dst;
    END IF;
END $$;
REVOKE ALL ON public.kg_ai_edge_access FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.kg_reset_edge_access() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        DELETE FROM public.kg_ai_edge_access;
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' AND NEW IS NOT DISTINCT FROM OLD THEN
        RETURN NULL;
    END IF;
    IF TG_OP <> 'INSERT' THEN
        DELETE FROM public.kg_ai_edge_access WHERE id=OLD.id;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        INSERT INTO public.kg_ai_edge_access(id) VALUES (NEW.id);
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION public.kg_reset_edge_access() FROM PUBLIC;
CREATE OR REPLACE TRIGGER kg_edge_ai_access AFTER INSERT OR DELETE OR UPDATE ON public.kg_edge
    FOR EACH ROW EXECUTE FUNCTION public.kg_reset_edge_access();
CREATE OR REPLACE TRIGGER kg_edge_ai_clear AFTER TRUNCATE ON public.kg_edge
    FOR EACH STATEMENT EXECUTE FUNCTION public.kg_reset_edge_access();

-- An endpoint edit/revoke invalidates its old relation approvals even on later re-share.
CREATE OR REPLACE VIEW public.kg_ai_link WITH (security_barrier=true) AS
WITH visible AS MATERIALIZED (
    SELECT c.scope,c.id,c.name,c.label,c.fields,a.revision FROM public.kg_ai_source c
    JOIN public.kg_ai_access a USING (id,scope)
)
SELECT e.id, e.type, e.src, s.name AS src_name, s.label AS src_label,
       e.dst, d.name AS dst_name, d.label AS dst_label, d.fields AS dst_fields, d.scope
FROM public.kg_edge e JOIN public.kg_ai_edge_access r ON r.id=e.id
JOIN visible s ON s.id=e.src AND s.scope=r.scope AND s.revision=r.src_revision
JOIN visible d ON d.id=e.dst AND d.scope=r.scope AND d.revision=r.dst_revision;
REVOKE ALL ON public.kg_ai_link FROM PUBLIC;

-- Web-only preview. Bind the decision to the reviewed edge AND endpoint versions.
CREATE OR REPLACE VIEW public.kg_ai_edge_status WITH (security_barrier=true) AS
WITH nodes AS MATERIALIZED (SELECT id, scope, revision, status FROM public.kg_ai_status)
SELECT s.scope, e.id, e.src, e.type, e.dst,
       r.revision::text || ':' || s.revision || ':' || d.revision AS revision,
       CASE WHEN r.scope=s.scope AND r.src_revision::text=s.revision
                 AND r.dst_revision::text=d.revision THEN
                CASE WHEN s.status IN ('keyword','ready') AND d.status IN ('keyword','ready')
                     THEN 'shared' ELSE 'suspended' END
            WHEN s.status NOT IN ('keyword','ready') OR d.status NOT IN ('keyword','ready')
                 OR (r.scope IS NOT NULL AND r.scope<>s.scope) THEN 'blocked'
            ELSE 'internal' END AS status
FROM public.kg_edge e JOIN public.kg_ai_edge_access r USING (id)
JOIN nodes s ON s.id=e.src JOIN nodes d ON d.id=e.dst AND d.scope=s.scope;
REVOKE ALL ON public.kg_ai_edge_status FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.kg_ai_share_edges(target_scope text, target text, selection jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE changed integer;
BEGIN
    LOCK TABLE public.kg_edge, public.kg_ai_access, public.kg_ai_withheld, public.kg_ai_scope IN SHARE MODE;
    UPDATE public.kg_ai_edge_access a
       SET scope=CASE WHEN target='agent' THEN target_scope END, revision=gen_random_uuid(),
           src_revision=CASE WHEN target='agent' THEN src.revision END,
           dst_revision=CASE WHEN target='agent' THEN dst.revision END
      FROM jsonb_to_recordset(selection) r(id text,revision text)
      JOIN public.kg_ai_edge_status s ON s.id=r.id AND s.scope=target_scope AND s.revision=r.revision
      JOIN public.kg_ai_access src ON src.id=s.src
      JOIN public.kg_ai_access dst ON dst.id=s.dst
     WHERE a.id=r.id AND a.revision::text=split_part(s.revision,':',1)
       AND ((target='agent' AND s.status='internal') OR
            (target='internal' AND s.status IN ('shared','suspended')));
    GET DIAGNOSTICS changed = ROW_COUNT;
    IF changed=0 OR changed<>jsonb_array_length(selection) THEN
        RAISE EXCEPTION 'Relationship selection changed' USING ERRCODE='P0058';
    END IF;
    RETURN changed;
END $$;
REVOKE ALL ON FUNCTION public.kg_ai_share_edges(text,text,jsonb) FROM PUBLIC;
