-- Run as owner in one transaction, after independent relationship sharing.
DO $$
BEGIN
    IF (SELECT count(*) FROM public.kg_ai_binding) <> 1 OR
       to_regclass('public.kg_ai_edge_status') IS NULL THEN
        RAISE EXCEPTION 'Independent sharing and one bound graph required';
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.kg_history_start (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    scope text NOT NULL CHECK (scope IN ('demo','live')),
    started timestamptz NOT NULL DEFAULT now()
);
INSERT INTO public.kg_history_start(scope) SELECT scope FROM public.kg_ai_binding ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS public.kg_graph_version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded timestamptz NOT NULL DEFAULT clock_timestamp(),
    source text NOT NULL,
    actor text NOT NULL,
    author text NOT NULL,
    draft_id text,
    revision integer,
    undo_of bigint UNIQUE REFERENCES public.kg_graph_version,
    counts jsonb NOT NULL,
    affected text[] NOT NULL,
    changes jsonb NOT NULL
);
-- Existing records keep their original deltas. Never invent fingerprints for them.
ALTER TABLE public.kg_graph_version DROP CONSTRAINT IF EXISTS kg_graph_version_source_check;
ALTER TABLE public.kg_graph_version ADD CONSTRAINT kg_graph_version_source_check
    CHECK (source IN ('web','import','publication','revision','undo','restore'));
ALTER TABLE public.kg_graph_version
    ADD COLUMN IF NOT EXISTS restored_from bigint REFERENCES public.kg_graph_version,
    ADD COLUMN IF NOT EXISTS parent_id bigint REFERENCES public.kg_graph_version,
    ADD COLUMN IF NOT EXISTS before_hash text,
    ADD COLUMN IF NOT EXISTS after_hash text;
CREATE INDEX IF NOT EXISTS kg_version_author ON public.kg_graph_version(author,id);
CREATE TABLE IF NOT EXISTS public.kg_undo_request (
    version_id bigint PRIMARY KEY REFERENCES public.kg_graph_version,
    requester text NOT NULL,
    requested timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    reviewer text,
    decided timestamptz
);
REVOKE ALL ON public.kg_history_start, public.kg_graph_version, public.kg_undo_request FROM PUBLIC;

CREATE OR REPLACE FUNCTION public.kg_request_undo(target text, account text, version bigint)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    LOCK TABLE public.kg_node, public.kg_edge IN SHARE ROW EXCLUSIVE MODE;
    INSERT INTO public.kg_undo_request(version_id,requester)
    SELECT v.id, v.author FROM public.kg_graph_version v
    JOIN public.kg_history_start h ON h.scope=target
    JOIN public.kg_ai_binding b ON b.scope=h.scope
    WHERE v.id=version AND v.author=account AND v.source NOT IN ('undo','restore')
      AND NOT EXISTS (SELECT FROM public.kg_graph_version WHERE undo_of=v.id)
    ON CONFLICT DO NOTHING;
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION public.kg_request_undo(text,text,bigint) FROM PUBLIC;

-- The MCP role cannot read changes, object identifiers, or teaching text.
CREATE OR REPLACE VIEW public.kg_version_summary WITH (security_barrier=true) AS
SELECT b.scope,v.author,v.id,v.recorded,v.source,v.counts,r.status,u.id AS undone_by
FROM public.kg_graph_version v
CROSS JOIN public.kg_history_start h JOIN public.kg_ai_binding b USING (scope)
LEFT JOIN public.kg_undo_request r ON r.version_id=v.id
LEFT JOIN public.kg_graph_version u ON u.undo_of=v.id;
REVOKE ALL ON public.kg_version_summary FROM PUBLIC;
