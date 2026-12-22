-- gold/commerce/product_sales: one row per UTC day, currency and product.
-- What each measure means: docs/business-rules.md. Change a definition there first.
WITH sales AS (
    SELECT
        order_id, currency,
        CAST(placed_at AT TIME ZONE 'UTC' AS DATE) AS day,
        CASE
            WHEN status IN ('paid', 'processing', 'shipped', 'delivered', 'refunded') THEN TRUE
            WHEN status IN ('pending', 'cancelled') THEN FALSE
            ELSE error('unknown order status: ' || coalesce(status, 'NULL'))
        END AS is_sale
    FROM orders
),
totals AS (
    -- One item belongs to one order. No amount of the order is read here: it would count once per item.
    SELECT
        s.day, s.currency, i.product_id,
        sum(i.quantity) AS units,
        sum(i.quantity * i.unit_price) AS gross,
        sum(i.discount_amount) AS discount
    FROM order_items AS i
    JOIN sales AS s USING (order_id)
    WHERE s.is_sale
    GROUP BY s.day, s.currency, i.product_id
)
SELECT
    t.day, t.currency, t.product_id,
    -- LEFT JOIN: a sale stays when its product is not in silver yet (these columns are then NULL).
    p.sku, p.name AS product_name, c.name AS category, parent.name AS parent_category,
    CAST(t.units AS BIGINT) AS units,
    CAST(t.gross AS DECIMAL(18, 2)) AS item_gross_amount,
    CAST(t.discount AS DECIMAL(18, 2)) AS item_discount_amount,
    CAST(t.gross - t.discount AS DECIMAL(18, 2)) AS item_net_amount
FROM totals AS t
LEFT JOIN products AS p USING (product_id)
LEFT JOIN categories AS c ON c.category_id = p.category_id
LEFT JOIN categories AS parent ON parent.category_id = c.parent_category_id
