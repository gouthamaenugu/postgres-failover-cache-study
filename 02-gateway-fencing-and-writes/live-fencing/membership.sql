CREATE FUNCTION restart.membership(key_id integer, admission_epoch bigint, payload text)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog,pg_temp AS $$
DECLARE current_epoch bigint;
DECLARE stored text;
BEGIN
    SELECT epoch INTO STRICT current_epoch FROM restart.authority
      WHERE grp = key_id / 16 FOR SHARE;
    IF admission_epoch IS DISTINCT FROM current_epoch THEN
        RAISE EXCEPTION 'expired write admission' USING ERRCODE = 'P0001';
    END IF;
    IF payload IS NULL THEN
        DELETE FROM restart.item WHERE k = key_id RETURNING v INTO STRICT stored;
        RETURN NULL;
    END IF;
    INSERT INTO restart.item VALUES (key_id,payload) RETURNING v INTO STRICT stored;
    RETURN stored;
END
$$;
REVOKE ALL ON FUNCTION restart.membership(integer,bigint,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION restart.membership(integer,bigint,text) TO restart_writer;
