-- demo.sh source: the other database, MySQL, knows about warehouses and parcels.
SELECT shipment_number, order_number, carrier, status, destination_city, shipped_at, delivered_at
FROM shipments ORDER BY shipment_id DESC LIMIT 5;
SELECT (SELECT COUNT(*) FROM warehouses) AS warehouses, (SELECT COUNT(*) FROM shipments) AS shipments,
       (SELECT COUNT(*) FROM shipment_events) AS shipment_events;
