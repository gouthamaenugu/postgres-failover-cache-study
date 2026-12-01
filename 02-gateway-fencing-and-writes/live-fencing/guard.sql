CREATE TABLE restart.read_guard (k integer PRIMARY KEY, stamp bigint NOT NULL);
CREATE FUNCTION restart.mark_change() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE changed integer;
BEGIN
    IF TG_OP = 'UPDATE' AND NEW.k <> OLD.k THEN
        RAISE EXCEPTION 'key-changing updates outside fixture contract';
    END IF;
    IF TG_OP = 'DELETE' THEN changed := OLD.k; ELSE changed := NEW.k; END IF;
    INSERT INTO restart.read_guard AS g VALUES (changed, 1)
      ON CONFLICT (k) DO UPDATE SET stamp = g.stamp + 1;
    RETURN NULL;
END
$$;
CREATE TRIGGER stamp_write AFTER INSERT OR UPDATE OR DELETE ON restart.item
FOR EACH ROW EXECUTE FUNCTION restart.mark_change();
GRANT SELECT ON restart.read_guard, restart.authority TO restart_writer;
