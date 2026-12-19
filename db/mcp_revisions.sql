-- Optional, after ai_search.sql and mcp_drafts.sql. Never expose internal nodes
-- or give MCP access to the approval table. Revoke/edit/re-share changes the UUID.
CREATE OR REPLACE VIEW public.kg_mcp_editable WITH (security_barrier=true) AS
SELECT s.scope, s.id, s.label, s.name, s.subtype, s.fields AS props,
       a.revision::text AS base_version
FROM public.kg_ai_source s JOIN public.kg_ai_access a USING (id,scope);
REVOKE ALL ON public.kg_mcp_editable FROM PUBLIC;
