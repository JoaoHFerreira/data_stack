-- demo.sh break-row: a coupon larger than the order. The database accepts it, because the total is still
-- the sum of its parts (orders_grand_total_chk). The silver job does not: its rule on grand_total has
-- min 0 and action quarantine. Each call breaks one more order, so the step can be shown again, until
-- the job would stop: it accepts that 1% of the rows are rejected (max_rejected_ratio).
\pset footer off
DO $$ BEGIN
    IF (SELECT count(*) FILTER (WHERE grand_total < 0) + 1 > 0.01 * count(*) FROM sales.orders) THEN
        RAISE EXCEPTION 'enough orders are broken: with one more, over 1%% of them, the pipeline stops';
    END IF;
END $$;
-- \gset fails when there is no row, and with it the step.
SELECT order_id FROM sales.orders
WHERE status IN ('paid', 'processing', 'shipped', 'delivered') AND grand_total >= 0
ORDER BY placed_at DESC, order_id DESC LIMIT 1 \gset

\echo 'The newest order that was a sale, before'
SELECT order_id, order_number, (placed_at AT TIME ZONE 'UTC')::date AS day, status, currency,
       subtotal, shipping_total, tax_total, discount_total, grand_total
FROM sales.orders WHERE order_id = :order_id;

UPDATE sales.orders
SET discount_total = subtotal + shipping_total + tax_total + 10, grand_total = -10
WHERE order_id = :order_id;

\echo 'The same order with a coupon that is 10.00 too large'
SELECT order_id, order_number, (placed_at AT TIME ZONE 'UTC')::date AS day, status, currency,
       subtotal, shipping_total, tax_total, discount_total, grand_total
FROM sales.orders WHERE order_id = :order_id;
