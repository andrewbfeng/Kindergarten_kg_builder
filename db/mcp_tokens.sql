-- Optional per-database migration. Apply as the owner before enabling MCP.
CREATE TABLE IF NOT EXISTS public.kg_mcp_token (
    account text PRIMARY KEY CHECK (account ~ '^(OWNER|DEMO|T[0-9]{2,})$'),
    digest text NOT NULL UNIQUE CHECK (digest ~ '^[a-f0-9]{64}$'),
    suffix text NOT NULL CHECK (length(suffix) = 4),
    generation uuid NOT NULL DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON public.kg_mcp_token FROM PUBLIC;
