BEGIN;
LOCK TABLE public.items IN SHARE ROW EXCLUSIVE MODE;
CREATE SEQUENCE public.tpds_revision AS bigint NO CYCLE CACHE 1;
CREATE TABLE public.tpds_stamps (id integer PRIMARY KEY, rev bigint NOT NULL);
INSERT INTO public.tpds_stamps
SELECT id, nextval('public.tpds_revision') FROM public.items;
CREATE FUNCTION public.tpds_stamp_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND OLD.id <> NEW.id) THEN
        INSERT INTO public.tpds_stamps VALUES (OLD.id, nextval('public.tpds_revision'))
        ON CONFLICT (id) DO UPDATE SET rev = excluded.rev;
    END IF;
    IF TG_OP <> 'DELETE' THEN
        INSERT INTO public.tpds_stamps VALUES (NEW.id, nextval('public.tpds_revision'))
        ON CONFLICT (id) DO UPDATE SET rev = excluded.rev;
    END IF;
    RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION public.tpds_stamp_change() FROM PUBLIC;
CREATE TRIGGER tpds_track AFTER INSERT OR UPDATE OR DELETE ON public.items
FOR EACH ROW EXECUTE FUNCTION public.tpds_stamp_change();
COMMIT;
