-- Additive, per database. Existing MCP credentials stay in kg_mcp_token.
CREATE TABLE IF NOT EXISTS public.kg_agent_client (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account text NOT NULL CHECK (account ~ '^(OWNER|DEMO|T[0-9]{2,})$'),
    name text NOT NULL CHECK (length(name) BETWEEN 1 AND 40),
    access text NOT NULL CHECK (access IN ('read', 'drafts', 'write')),
    digest text NOT NULL UNIQUE CHECK (digest ~ '^[a-f0-9]{64}$'),
    suffix text NOT NULL CHECK (length(suffix) = 4),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    UNIQUE (account, name)
);
REVOKE ALL ON public.kg_agent_client FROM PUBLIC;
