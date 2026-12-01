CREATE SCHEMA restart;
CREATE TABLE restart.authority (grp integer PRIMARY KEY, epoch bigint NOT NULL);
CREATE TABLE restart.item (k integer PRIMARY KEY, v text NOT NULL);
CREATE ROLE restart_writer LOGIN;
GRANT USAGE ON SCHEMA restart TO restart_writer;
GRANT SELECT ON restart.item TO restart_writer;

CREATE FUNCTION restart.put(key_id integer, admission_epoch bigint, new_value text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE current_epoch bigint;
DECLARE stored text;
BEGIN
    SELECT epoch INTO STRICT current_epoch FROM restart.authority
      WHERE grp = key_id / 16 FOR SHARE;
    IF admission_epoch IS DISTINCT FROM current_epoch THEN
        RAISE EXCEPTION 'expired write admission' USING ERRCODE = 'P0001';
    END IF;
    UPDATE restart.item SET v = new_value WHERE k = key_id RETURNING v INTO STRICT stored;
    RETURN stored;
END
$$;
REVOKE ALL ON FUNCTION restart.put(integer, bigint, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION restart.put(integer, bigint, text) TO restart_writer;
