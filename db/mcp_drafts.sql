-- Optional, per-database. No changes to graph tables or token privileges.
CREATE TABLE IF NOT EXISTS public.kg_mcp_draft (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    author text NOT NULL CHECK (author ~ '^(OWNER|DEMO|T[0-9]{2,})$'),
    draft_id text NOT NULL CHECK (length(draft_id) BETWEEN 1 AND 128),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    graph jsonb NOT NULL CHECK (jsonb_typeof(graph) = 'object' AND octet_length(graph::text) <= 32768),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    reviewer text,
    decided_at timestamptz,
    UNIQUE (author, draft_id),
    CHECK ((status = 'pending' AND reviewer IS NULL AND decided_at IS NULL)
        OR (status <> 'pending' AND reviewer IS NOT NULL AND decided_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS kg_draft_pending ON public.kg_mcp_draft (id) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS kg_draft_author ON public.kg_mcp_draft (author, status, id);
REVOKE ALL ON public.kg_mcp_draft FROM PUBLIC;
