-- Web only. Run as database owner in the verified, bound graph.
CREATE TABLE IF NOT EXISTS public.kg_model_settings (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    scope text NOT NULL CHECK (scope IN ('demo','live')),
    revision uuid NOT NULL DEFAULT gen_random_uuid(),
    sealed bytea
);
REVOKE ALL ON public.kg_model_settings FROM PUBLIC;
INSERT INTO public.kg_model_settings(scope) SELECT scope FROM public.kg_ai_binding
ON CONFLICT (singleton) DO NOTHING;
