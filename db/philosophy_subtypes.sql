-- #115. Existing databases only. New installs register ontology/ontology.json.
DO $$
DECLARE
    existing jsonb;
    additions CONSTANT jsonb := '{
        "DevelopmentNeed": "儿童发展需要 – 儿童成长中需要什么机会或支持？",
        "DevelopmentGoal": "儿童发展目标 – 希望儿童逐渐能做到什么？",
        "KeyExperience": "关键经验 – 儿童能在新情境里继续运用什么理解或方法？"
    }';
BEGIN
    SELECT subtypes INTO existing FROM public.kg_label WHERE label = 'Philosophy' FOR UPDATE;
    IF NOT FOUND OR jsonb_typeof(existing) <> 'object'
       OR NOT (existing ?& ARRAY['CoreValue','EducationView','PracticeRule','CurriculumView'])
       OR EXISTS (SELECT FROM jsonb_each(additions) WHERE existing ? key AND existing -> key <> value) THEN
        RAISE EXCEPTION 'Missing or conflicting Philosophy registry. Check the ontology before upgrading.';
    END IF;
    IF NOT existing @> additions THEN
        UPDATE public.kg_label SET subtypes = existing || additions WHERE label = 'Philosophy';
    END IF;
END $$;
