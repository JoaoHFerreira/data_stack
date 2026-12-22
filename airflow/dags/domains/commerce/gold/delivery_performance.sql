-- gold/commerce/delivery_performance: one row per UTC month of shipping, warehouse and carrier.
-- What each measure means: docs/business-rules.md. Change a definition there first.
WITH shipped AS (
    SELECT
        CAST(date_trunc('month', shipped_at AT TIME ZONE 'UTC') AS DATE) AS month,
        warehouse_id, carrier, delivered_at,
        CAST(delivered_at AT TIME ZONE 'UTC' AS DATE) <= estimated_delivery_on AS is_on_time,
        epoch(delivered_at - shipped_at) / 86400.0 AS days
    FROM shipments
    WHERE shipped_at IS NOT NULL
)
SELECT
    s.month, s.warehouse_id, s.carrier,
    w.warehouse_code, w.name AS warehouse_name,
    count(*) AS shipments,
    count(s.delivered_at) AS delivered,
    count(*) FILTER (WHERE s.is_on_time) AS on_time,
    count(*) FILTER (WHERE NOT s.is_on_time) AS late,
    avg(s.days) AS days_to_deliver_avg,
    quantile_cont(s.days, 0.95) AS days_to_deliver_p95
FROM shipped AS s
LEFT JOIN warehouses AS w USING (warehouse_id)
GROUP BY s.month, s.warehouse_id, s.carrier, w.warehouse_code, w.name
