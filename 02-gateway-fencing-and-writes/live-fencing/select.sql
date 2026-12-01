WITH candidate AS (
  SELECT %(key)s::integer AS k, %(origin)s::integer AS origin,
         %(epoch)s::bigint AS epoch, %(stamp)s::bigint AS stamp, %(payload)s::text AS payload
), decision AS MATERIALIZED (
  SELECT c.k, c.payload, a.epoch, g.stamp,
         COALESCE(c.k = c.origin AND c.payload IS NOT NULL AND
                  c.epoch = a.epoch AND c.stamp = g.stamp, false) AS hit
    FROM candidate c
    JOIN restart.authority a ON a.grp = c.k / 16
    LEFT JOIN restart.read_guard g ON g.k = c.k
)
SELECT epoch, stamp, hit,
       CASE WHEN hit THEN payload ELSE (SELECT v FROM restart.item WHERE k = d.k) END
FROM decision d
