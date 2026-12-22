-- gold/commerce/daily_sales: one row per UTC day, currency, channel and country.
-- What each measure means: docs/business-rules.md. Change a definition there first.
WITH line_discounts AS (
    -- One row per order before the join: an order has many items, and its amounts must count once.
    SELECT order_id, sum(discount_amount) AS amount
    FROM order_items
    GROUP BY order_id
),
classified_orders AS (
    SELECT
        *,
        CASE
            WHEN status IN ('paid', 'processing', 'shipped', 'delivered', 'refunded') THEN 'sale'
            WHEN status IN ('pending', 'cancelled') THEN status
            ELSE error('unknown order status: ' || coalesce(status, 'NULL'))
        END AS kind
    FROM orders
),
movements AS (
    -- Orders on the day they were placed.
    SELECT
        CAST(o.placed_at AT TIME ZONE 'UTC' AS DATE) AS day,
        o.currency, o.channel, o.ship_to_country AS country,
        o.kind,
        o.subtotal + o.shipping_total + o.tax_total + coalesce(d.amount, 0) AS gross,
        o.discount_total + coalesce(d.amount, 0) AS discount,
        0 AS refund
    FROM classified_orders AS o
    LEFT JOIN line_discounts AS d USING (order_id)
    WHERE o.kind <> 'pending'
    UNION ALL
    -- Refunds on the day they were paid out, one row each. Only the order's labels are read here,
    -- never its amounts: an order can have several refunds.
    SELECT
        CAST(r.processed_at AT TIME ZONE 'UTC' AS DATE),
        o.currency, o.channel, o.ship_to_country,
        'refund', 0, 0, r.amount
    FROM refunds AS r
    JOIN classified_orders AS o USING (order_id)
    WHERE r.status = 'processed' AND o.kind = 'sale'
),
totals AS (
    SELECT
        day, currency, channel, country,
        count(*) FILTER (WHERE kind = 'sale') AS orders,
        count(*) FILTER (WHERE kind = 'cancelled') AS cancelled_orders,
        coalesce(sum(gross) FILTER (WHERE kind = 'sale'), 0) AS gross,
        coalesce(sum(discount) FILTER (WHERE kind = 'sale'), 0) AS discount,
        sum(refund) AS refund
    FROM movements
    GROUP BY day, currency, channel, country
)
SELECT
    day, currency, channel, country, orders, cancelled_orders,
    CAST(gross AS DECIMAL(18, 2)) AS gross_amount,
    CAST(discount AS DECIMAL(18, 2)) AS discount_amount,
    CAST(refund AS DECIMAL(18, 2)) AS refund_amount,
    CAST(gross - discount - refund AS DECIMAL(18, 2)) AS net_amount,
    CAST((gross - discount) / nullif(orders, 0) AS DECIMAL(18, 2)) AS average_order_value
FROM totals
