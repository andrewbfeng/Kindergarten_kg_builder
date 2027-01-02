-- #128. Installed before registering the ontology. For an existing site use
-- kg.py migrate-curriculum, which also checks and extends the registry.
ALTER TABLE public.kg_rel_type ADD COLUMN IF NOT EXISTS from_subtype text,
                              ADD COLUMN IF NOT EXISTS to_subtype text;

CREATE OR REPLACE FUNCTION public.kg_check_course_edge() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE
    rule public.kg_rel_type%ROWTYPE;
BEGIN
    SELECT * INTO rule FROM public.kg_rel_type WHERE rel_type=NEW.type;
    IF rule.from_subtype IS NOT NULL THEN
        -- Serialize with changes to either endpoint, including subtype-only updates.
        PERFORM 1 FROM public.kg_node WHERE id IN (NEW.src,NEW.dst) ORDER BY id FOR SHARE;
        IF NOT EXISTS (SELECT 1 FROM public.kg_node WHERE id=NEW.src
                       AND label=ANY(rule.from_labels) AND subtype=rule.from_subtype)
        OR NOT EXISTS (SELECT 1 FROM public.kg_node WHERE id=NEW.dst
                       AND label=ANY(rule.to_labels) AND subtype=rule.to_subtype) THEN
            RAISE EXCEPTION 'Invalid endpoint subtype for %', NEW.type;
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER kg_course_edge BEFORE INSERT OR UPDATE OF type,src,dst ON public.kg_edge
    FOR EACH ROW EXECUTE FUNCTION public.kg_check_course_edge();

CREATE OR REPLACE FUNCTION public.kg_check_course_node() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
    IF NEW.label='Philosophy' AND NEW.props ? 'domain' THEN
        IF NEW.subtype IS DISTINCT FROM 'DevelopmentGoal'
           OR jsonb_typeof(NEW.props->'domain') <> 'array'
           OR NOT (NEW.props->'domain' <@ '["健康","语言","社会","科学","艺术"]'::jsonb)
           OR jsonb_array_length(NEW.props->'domain') <>
              (SELECT count(DISTINCT value) FROM jsonb_array_elements(NEW.props->'domain')) THEN
            RAISE EXCEPTION 'Invalid development domain';
        END IF;
    END IF;
    IF TG_OP='UPDATE' AND (OLD.label, OLD.subtype) IS DISTINCT FROM (NEW.label, NEW.subtype)
       AND EXISTS (
           SELECT 1 FROM public.kg_edge e JOIN public.kg_rel_type r ON e.type=r.rel_type
           WHERE r.from_subtype IS NOT NULL AND
             ((e.src=OLD.id AND (NEW.subtype IS DISTINCT FROM r.from_subtype OR NOT NEW.label=ANY(r.from_labels)))
              OR (e.dst=OLD.id AND (NEW.subtype IS DISTINCT FROM r.to_subtype OR NOT NEW.label=ANY(r.to_labels))))
       ) THEN
        RAISE EXCEPTION 'Node change conflicts with a curriculum relationship';
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER kg_course_node BEFORE INSERT OR UPDATE OF label,subtype,props ON public.kg_node
    FOR EACH ROW EXECUTE FUNCTION public.kg_check_course_node();
