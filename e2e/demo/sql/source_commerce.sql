-- demo.sh source: one order in PostgreSQL, as the shop sees it.
\pset footer off
\echo 'The newest delivered order (sales.orders)'
SELECT order_id, order_number, status, currency, subtotal, discount_total, shipping_total, tax_total, grand_total,
       placed_at::timestamp(0) AS placed_at
FROM sales.orders WHERE status = 'delivered' ORDER BY placed_at DESC, order_id DESC LIMIT 1;

\echo 'Its items (sales.order_items)'
SELECT line_number, sku, product_name, quantity, unit_price, discount_amount, line_total
FROM sales.order_items
WHERE order_id = (SELECT order_id FROM sales.orders WHERE status = 'delivered'
                  ORDER BY placed_at DESC, order_id DESC LIMIT 1)
ORDER BY line_number;

\echo 'How much there is'
SELECT (SELECT count(*) FROM sales.orders) AS orders, (SELECT count(*) FROM sales.order_items) AS order_items,
       (SELECT count(*) FROM sales.refunds) AS refunds, (SELECT count(*) FROM sales.products) AS products;
