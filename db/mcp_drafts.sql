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

-- Narrow reference check for the MCP service. Never expose node fields or
-- infer ownership from an edge, a revision or a draft that was not approved.
CREATE OR REPLACE VIEW public.kg_mcp_current_additions WITH (security_barrier=true) AS
SELECT d.author, n.id, n.label,
       -- One concordant record suffices even after deletion and republication of the same ID.
       max(n.subtype) FILTER (WHERE n.label='Philosophy' AND n.subtype=item->>'subtype') AS subtype
FROM public.kg_mcp_draft d
CROSS JOIN LATERAL jsonb_array_elements(d.graph->'nodes') item
JOIN public.kg_node n ON n.id = item->>'id' AND n.label = item->>'label'
WHERE d.status='approved' AND NOT (d.graph ? 'updates')
GROUP BY d.author,n.id,n.label;
REVOKE ALL ON public.kg_mcp_current_additions FROM PUBLIC;
