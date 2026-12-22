-- The source database of the integration tests: the table of the `commerce__lake_daily` pipeline
-- (oltp_simulator, sales.orders), and one with untidy names and values.
CREATE SCHEMA sales;
CREATE TYPE sales.order_status AS ENUM ('pending', 'paid', 'shipped', 'delivered', 'cancelled');
CREATE TABLE sales.orders (
    order_id BIGINT PRIMARY KEY, order_number VARCHAR NOT NULL, customer_id BIGINT NOT NULL,
    status sales.order_status NOT NULL, channel VARCHAR NOT NULL, currency VARCHAR NOT NULL,
    subtotal DECIMAL(12,2) NOT NULL, discount_total DECIMAL(12,2) NOT NULL,
    shipping_total DECIMAL(12,2) NOT NULL, tax_total DECIMAL(12,2) NOT NULL,
    grand_total DECIMAL(12,2) NOT NULL, coupon_code VARCHAR, shipping_address_id BIGINT,
    billing_address_id BIGINT, ship_to_city VARCHAR NOT NULL, ship_to_state VARCHAR NOT NULL,
    ship_to_postal_code VARCHAR NOT NULL, ship_to_country VARCHAR NOT NULL,
    placed_at TIMESTAMPTZ NOT NULL, paid_at TIMESTAMPTZ, shipped_at TIMESTAMPTZ,
    delivered_at TIMESTAMPTZ, cancelled_at TIMESTAMPTZ, cancel_reason VARCHAR, notes VARCHAR,
    metadata JSON NOT NULL, created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL
);
INSERT INTO sales.orders
SELECT i, 'ORD-' || i, 100 + i, 'paid', 'web', 'brl', 10 * i, 0, 5, 0, 10 * i + 5,
       CASE WHEN i % 2 = 0 THEN ' SAVE10 ' ELSE '' END, i, i, 'Recife', 'PE', '50000-000', 'br',
       TIMESTAMPTZ '2026-12-01 10:00:00+00' + i * INTERVAL 1 HOUR, NULL, NULL, NULL, NULL, NULL,
       'note ' || i, '{"a": 1}', TIMESTAMPTZ '2026-12-01 10:00:00+00', TIMESTAMPTZ '2026-12-02 10:00:00+00'
FROM range(1, 201) AS t(i);
-- A refund larger than the order: silver_orders puts it in the quarantine (range:grand_total).
UPDATE sales.orders SET grand_total = -1 WHERE order_id = 42;

CREATE SCHEMA crm;
CREATE TABLE crm.clients (
    "ClientID" VARCHAR, "FullName" VARCHAR, "EMail" VARCHAR, "SignupDate" VARCHAR,
    "CreditLimit" VARCHAR, "Country" VARCHAR, "InternalNote" VARCHAR, "UpdatedAt" TIMESTAMP
);
INSERT INTO crm.clients VALUES
    (' 1 ', ' Ana ',  'ANA@X.COM',   '2026-01-01', '10.5',  'BR',   'kept',                 '2026-12-01 10:00:00'),
    ('2',   'Bia',    'bia@x.com',   '2026-01-02', '20',    'BR',   'older version',        '2026-12-01 10:00:00'),
    ('2 ',  'Bia B.', 'bia@x.com',   '2026-01-02', '25',    NULL,   'kept, newer version',  '2026-12-02 10:00:00'),
    ('3',   'Caio',   NULL,          '2026-01-03', '30',    'BR',   'dropped: no e-mail',   '2026-12-01 10:00:00'),
    ('4',   'Duda',   'duda@x.com',  '2026-01-04', '-5',    'BR',   'quarantined: limit',   '2026-12-01 10:00:00'),
    ('5',   'Eva',    'eva@x.com',   '2026-13-45', '50',    'BR',   'quarantined: date',    '2026-12-01 10:00:00'),
    ('6',   'Test',   'test@x.com',  '2026-01-06', '60',    'TEST', 'filtered',             '2026-12-01 10:00:00'),
    ('7',   'Gil',    'same@x.com',  '2026-01-07', '70',    'PT',   'quarantined: not unique', '2026-12-01 10:00:00'),
    ('8',   'Hugo',   'Same@x.com ', '2026-01-08', '80',    'PT',   'quarantined: not unique', '2026-12-01 10:00:00'),
    ('9',   'Iris',   'iris@x.com',  '2026-01-09', '90',    'BR',   'not read by silver',   '2020-01-01 00:00:00');
