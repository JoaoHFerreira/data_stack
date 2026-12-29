-- demo.sh change-order: the shop puts a coupon on the newest order. Prints only the id of the order.
UPDATE sales.orders SET coupon_code = :'coupon'
WHERE order_id = (SELECT order_id FROM sales.orders ORDER BY placed_at DESC, order_id DESC LIMIT 1)
RETURNING order_id;
