"""The changes the test makes in the source databases, on the simulator's schema."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Change:
    connector: str  # postgres | mysql
    operation: str  # insert | update | delete
    tables: tuple[str, ...]  # the captured tables that get an event
    statement: str


CHANGES = (
    # ---------------------------------------------------------------- PostgreSQL commerce
    Change(
        "postgres",
        "insert",
        ("crm.customers",),
        """INSERT INTO crm.customers (customer_uuid, email, first_name, last_name, locale, country_code,
                                      birth_date, tags, preferences)
           VALUES (gen_random_uuid(), 'cdc-e2e@example.com', 'Ana', 'São João', 'pt-BR', 'BR',
                   '1990-02-28', '{cdc,e2e}', '{"from": "cdc-e2e", "score": 1.5}')""",
    ),
    Change(
        "postgres",
        "insert",
        ("sales.orders",),
        """INSERT INTO sales.orders (order_number, customer_id, channel, currency, subtotal, grand_total,
                                     ship_to_city, ship_to_state, ship_to_postal_code, ship_to_country,
                                     placed_at)
           SELECT 'CDC-E2E-1', customer_id, 'web', 'BRL', 100.10, 100.10,
                  'São Paulo', 'SP', '01000-000', 'BR', now()
           FROM crm.customers WHERE email = 'cdc-e2e@example.com'""",
    ),
    Change(
        "postgres",
        "insert",
        ("sales.order_items",),
        """INSERT INTO sales.order_items (order_id, line_number, product_id, sku, product_name, quantity,
                                          unit_price, line_total)
           SELECT o.order_id, 1, p.product_id, p.sku, p.name, 2, 50.05, 100.10
           FROM sales.orders o, sales.products p
           WHERE o.order_number = 'CDC-E2E-1' ORDER BY p.product_id LIMIT 1""",
    ),
    Change(
        "postgres",
        "insert",
        ("sales.payments",),
        """INSERT INTO sales.payments (payment_uuid, order_id, method, amount, currency, provider)
           SELECT gen_random_uuid(), order_id, 'pix', 100.10, 'BRL', 'cdc-e2e'
           FROM sales.orders WHERE order_number = 'CDC-E2E-1'""",
    ),
    Change(
        "postgres",
        "update",
        ("crm.customers",),
        """UPDATE crm.customers SET loyalty_points = loyalty_points + 7, phone = NULL,
                                    tags = tags || '{changed}'
           WHERE customer_id = (SELECT min(customer_id) FROM crm.customers)""",
    ),
    Change(
        "postgres",
        "update",
        ("sales.orders",),
        """UPDATE sales.orders SET notes = 'changed by cdc-e2e', shipping_total = shipping_total + 0.01,
                                   grand_total = grand_total + 0.01
           WHERE order_id = (SELECT min(order_id) FROM sales.orders)""",
    ),
    Change(
        "postgres",
        "update",
        ("sales.order_items",),
        """UPDATE sales.order_items SET quantity = quantity + 1, line_total = line_total + unit_price
           WHERE order_item_id = (SELECT min(order_item_id) FROM sales.order_items)""",
    ),
    Change(
        "postgres",
        "update",
        ("sales.payments",),
        """UPDATE sales.payments SET provider_reference = 'cdc-e2e'
           WHERE payment_id = (SELECT min(payment_id) FROM sales.payments)""",
    ),
    # The order takes its items along (ON DELETE CASCADE); its payments have to go first.
    Change(
        "postgres",
        "delete",
        ("sales.payments", "sales.orders", "sales.order_items"),
        """WITH victim AS (
               SELECT max(o.order_id) AS order_id FROM sales.orders o
               WHERE o.order_number <> 'CDC-E2E-1'
                 AND EXISTS (SELECT FROM sales.payments p WHERE p.order_id = o.order_id)
                 AND NOT EXISTS (SELECT FROM sales.refunds r WHERE r.order_id = o.order_id)
           ), deleted_payments AS (
               DELETE FROM sales.payments p USING victim v WHERE p.order_id = v.order_id
           )
           DELETE FROM sales.orders o USING victim v WHERE o.order_id = v.order_id""",
    ),
    Change(
        "postgres",
        "delete",
        ("crm.customers",),
        """DELETE FROM crm.customers WHERE customer_id = (
               SELECT max(c.customer_id) FROM crm.customers c
               WHERE NOT EXISTS (SELECT FROM sales.orders o WHERE o.customer_id = c.customer_id))""",
    ),
    # ------------------------------------------------------------------- MySQL operations
    Change(
        "mysql",
        "insert",
        ("operations.inventory",),
        """INSERT INTO inventory (warehouse_id, sku, quantity_on_hand, last_counted_at)
           SELECT warehouse_id, 'CDC-000001', 5, NOW(6) FROM warehouses ORDER BY warehouse_id LIMIT 1""",
    ),
    Change(
        "mysql",
        "insert",
        ("operations.stock_movements",),
        """INSERT INTO stock_movements (warehouse_id, sku, movement_type, quantity, reference_type,
                                        occurred_at)
           SELECT warehouse_id, sku, 'adjustment', 5, 'cycle_count', NOW(6)
           FROM inventory WHERE sku = 'CDC-000001'""",
    ),
    Change(
        "mysql",
        "insert",
        ("operations.shipments",),
        """INSERT INTO shipments (shipment_number, order_id, order_number, warehouse_id, carrier,
                                  destination_city, destination_state, destination_postal_code,
                                  destination_country, weight_kg, shipping_cost, currency, items)
           SELECT 'CDC-E2E-1', 1, 'CDC-E2E-1', warehouse_id, 'jadlog',
                  'São Paulo', 'SP', '01000-000', 'BR', 1.250, 9.90, 'BRL',
                  '[{"sku": "CDC-000001", "quantity": 2}]'
           FROM warehouses ORDER BY warehouse_id LIMIT 1""",
    ),
    Change(
        "mysql",
        "insert",
        ("operations.shipment_events",),
        """INSERT INTO shipment_events (shipment_id, event_type, event_time, carrier_payload)
           SELECT shipment_id, 'created', NOW(6), '{"by": "cdc-e2e"}'
           FROM shipments WHERE shipment_number = 'CDC-E2E-1'""",
    ),
    Change(
        "mysql",
        "update",
        ("operations.inventory",),
        "UPDATE inventory SET quantity_on_hand = quantity_on_hand + 3 ORDER BY inventory_id LIMIT 1",
    ),
    Change(
        "mysql",
        "update",
        ("operations.stock_movements",),
        "UPDATE stock_movements SET note = 'changed by cdc-e2e' ORDER BY movement_id LIMIT 1",
    ),
    Change(
        "mysql",
        "update",
        ("operations.shipments",),
        """UPDATE shipments SET status = 'delivered', delivered_at = NOW(6), signature_required = 1
           ORDER BY shipment_id LIMIT 1""",
    ),
    Change(
        "mysql",
        "update",
        ("operations.shipment_events",),
        "UPDATE shipment_events SET description = 'changed by cdc-e2e' ORDER BY event_id LIMIT 1",
    ),
    Change(
        "mysql",
        "delete",
        ("operations.inventory",),
        "DELETE FROM inventory WHERE sku <> 'CDC-000001' ORDER BY inventory_id DESC LIMIT 1",
    ),
    Change(
        "mysql",
        "delete",
        ("operations.stock_movements",),
        "DELETE FROM stock_movements WHERE sku <> 'CDC-000001' ORDER BY movement_id DESC LIMIT 1",
    ),
    # Events first: MySQL does not write the rows that ON DELETE CASCADE removes to its binlog,
    # so CDC would never see them go (cdc/README.md).
    Change(
        "mysql",
        "delete",
        ("operations.shipment_events",),
        """DELETE FROM shipment_events WHERE shipment_id = (
               SELECT max(shipment_id) FROM shipments WHERE shipment_number <> 'CDC-E2E-1')""",
    ),
    Change(
        "mysql",
        "delete",
        ("operations.shipments",),
        "DELETE FROM shipments WHERE shipment_number <> 'CDC-E2E-1' ORDER BY shipment_id DESC LIMIT 1",
    ),
)
