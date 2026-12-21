"""DDL for the MySQL ``operations`` database (InnoDB, utf8mb4).

``updated_at`` uses ``ON UPDATE CURRENT_TIMESTAMP(6)``: MySQL bumps it only when a
row really changes and the UPDATE does not set ``updated_at`` itself. All
``DATETIME(6)`` values are UTC (the simulator's sessions use ``time_zone='+00:00'``).

Cross-database references are plain columns, never foreign keys:
``sku`` -> ``commerce.sales.products.sku``; ``shipments.order_id`` /
``shipments.order_number`` -> ``commerce.sales.orders``.
"""

from __future__ import annotations

from oltp_simulator.schema.tables import MYSQL_TABLES

TABLE_OPTIONS = "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci"

TIMESTAMPS = """
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),"""

CARRIERS = ("correios", "jadlog", "loggi", "ups", "fedex", "usps")
SERVICE_LEVELS = ("standard", "express", "same_day")
SHIPMENT_STATUSES = (
    "created",
    "picking",
    "packed",
    "shipped",
    "in_transit",
    "out_for_delivery",
    "delivered",
    "cancelled",
)
EVENT_TYPES = (*SHIPMENT_STATUSES, "exception")
MOVEMENT_TYPES = ("opening_balance", "receipt", "shipment", "adjustment", "return")
REFERENCE_TYPES = ("initial_load", "purchase_order", "sales_order", "cycle_count", "customer_return")
PO_STATUSES = ("draft", "submitted", "confirmed", "received", "cancelled")


def _enum(values: tuple[str, ...]) -> str:
    return "ENUM(" + ", ".join(f"'{v}'" for v in values) + ")"


TABLES_DDL: dict[str, str] = {
    "warehouses": f"""
CREATE TABLE IF NOT EXISTS warehouses (
  warehouse_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  warehouse_code VARCHAR(16) NOT NULL,
  name VARCHAR(120) NOT NULL,
  city VARCHAR(120) NOT NULL,
  state_code VARCHAR(8) NOT NULL,
  country_code CHAR(2) NOT NULL,
  timezone VARCHAR(40) NOT NULL,
  capacity_units INT UNSIGNED NOT NULL,
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  opened_on DATE NOT NULL,{TIMESTAMPS}
  PRIMARY KEY (warehouse_id),
  UNIQUE KEY uk_warehouses_code (warehouse_code),
  KEY ix_warehouses_country (country_code)
) {TABLE_OPTIONS}""",
    "suppliers": f"""
CREATE TABLE IF NOT EXISTS suppliers (
  supplier_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  supplier_code VARCHAR(16) NOT NULL,
  name VARCHAR(200) NOT NULL,
  tax_id VARCHAR(32) NULL,
  contact_name VARCHAR(120) NULL,
  contact_email VARCHAR(254) NULL,
  phone VARCHAR(40) NULL,
  country_code CHAR(2) NOT NULL,
  city VARCHAR(120) NULL,
  rating DECIMAL(3,2) NULL,
  payment_terms_days SMALLINT UNSIGNED NOT NULL DEFAULT 30,
  is_active TINYINT(1) NOT NULL DEFAULT 1,
  is_deleted TINYINT(1) NOT NULL DEFAULT 0,
  deleted_at DATETIME(6) NULL,
  metadata JSON NULL,{TIMESTAMPS}
  PRIMARY KEY (supplier_id),
  UNIQUE KEY uk_suppliers_code (supplier_code),
  KEY ix_suppliers_updated_at (updated_at)
) {TABLE_OPTIONS}""",
    "supplier_products": f"""
CREATE TABLE IF NOT EXISTS supplier_products (
  supplier_product_id INT UNSIGNED NOT NULL AUTO_INCREMENT,
  supplier_id INT UNSIGNED NOT NULL,
  sku VARCHAR(32) NOT NULL COMMENT 'commerce.sales.products.sku',
  supplier_sku VARCHAR(40) NOT NULL,
  unit_cost DECIMAL(12,4) NOT NULL,
  currency CHAR(3) NOT NULL,
  lead_time_days SMALLINT UNSIGNED NOT NULL,
  min_order_qty INT UNSIGNED NOT NULL DEFAULT 1,
  is_preferred TINYINT(1) NOT NULL DEFAULT 0,{TIMESTAMPS}
  PRIMARY KEY (supplier_product_id),
  UNIQUE KEY uk_supplier_products (supplier_id, sku),
  KEY ix_supplier_products_sku (sku),
  CONSTRAINT fk_supplier_products_supplier FOREIGN KEY (supplier_id) REFERENCES suppliers (supplier_id)
) {TABLE_OPTIONS}""",
    "inventory": f"""
CREATE TABLE IF NOT EXISTS inventory (
  inventory_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  warehouse_id INT UNSIGNED NOT NULL,
  sku VARCHAR(32) NOT NULL COMMENT 'commerce.sales.products.sku',
  quantity_on_hand INT NOT NULL DEFAULT 0,
  quantity_reserved INT NOT NULL DEFAULT 0,
  reorder_point INT NOT NULL DEFAULT 10,
  reorder_quantity INT NOT NULL DEFAULT 50,
  bin_location VARCHAR(16) NULL,
  last_counted_at DATETIME(6) NULL,{TIMESTAMPS}
  PRIMARY KEY (inventory_id),
  UNIQUE KEY uk_inventory_wh_sku (warehouse_id, sku),
  KEY ix_inventory_sku (sku),
  KEY ix_inventory_updated_at (updated_at),
  CONSTRAINT fk_inventory_warehouse FOREIGN KEY (warehouse_id) REFERENCES warehouses (warehouse_id),
  CONSTRAINT chk_inventory_on_hand CHECK (quantity_on_hand >= 0),
  CONSTRAINT chk_inventory_reserved CHECK (quantity_reserved >= 0)
) {TABLE_OPTIONS}""",
    "stock_movements": f"""
CREATE TABLE IF NOT EXISTS stock_movements (
  movement_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  warehouse_id INT UNSIGNED NOT NULL,
  sku VARCHAR(32) NOT NULL COMMENT 'commerce.sales.products.sku',
  movement_type {_enum(MOVEMENT_TYPES)} NOT NULL,
  quantity INT NOT NULL COMMENT 'signed: + in, - out',
  reference_type {_enum(REFERENCE_TYPES)} NOT NULL,
  reference_code VARCHAR(32) NULL COMMENT 'po_number or commerce order_number',
  note VARCHAR(255) NULL,
  occurred_at DATETIME(6) NOT NULL,{TIMESTAMPS}
  PRIMARY KEY (movement_id),
  KEY ix_stock_movements_wh_sku (warehouse_id, sku),
  KEY ix_stock_movements_occurred_at (occurred_at),
  KEY ix_stock_movements_reference (reference_code),
  CONSTRAINT fk_stock_movements_warehouse FOREIGN KEY (warehouse_id) REFERENCES warehouses (warehouse_id),
  CONSTRAINT chk_stock_movements_quantity CHECK (quantity <> 0)
) {TABLE_OPTIONS}""",
    "purchase_orders": f"""
CREATE TABLE IF NOT EXISTS purchase_orders (
  po_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  po_number VARCHAR(20) NOT NULL,
  supplier_id INT UNSIGNED NOT NULL,
  warehouse_id INT UNSIGNED NOT NULL,
  status {_enum(PO_STATUSES)} NOT NULL DEFAULT 'draft',
  currency CHAR(3) NOT NULL,
  total_amount DECIMAL(14,2) NOT NULL DEFAULT 0,
  ordered_at DATETIME(6) NULL,
  expected_on DATE NULL,
  received_at DATETIME(6) NULL,
  notes TEXT NULL,{TIMESTAMPS}
  PRIMARY KEY (po_id),
  UNIQUE KEY uk_purchase_orders_number (po_number),
  KEY ix_purchase_orders_status (status),
  KEY ix_purchase_orders_updated_at (updated_at),
  CONSTRAINT fk_purchase_orders_supplier FOREIGN KEY (supplier_id) REFERENCES suppliers (supplier_id),
  CONSTRAINT fk_purchase_orders_warehouse FOREIGN KEY (warehouse_id) REFERENCES warehouses (warehouse_id)
) {TABLE_OPTIONS}""",
    "purchase_order_lines": f"""
CREATE TABLE IF NOT EXISTS purchase_order_lines (
  po_line_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  po_id BIGINT UNSIGNED NOT NULL,
  line_number SMALLINT UNSIGNED NOT NULL,
  sku VARCHAR(32) NOT NULL COMMENT 'commerce.sales.products.sku',
  quantity_ordered INT UNSIGNED NOT NULL,
  quantity_received INT UNSIGNED NOT NULL DEFAULT 0,
  unit_cost DECIMAL(12,4) NOT NULL,{TIMESTAMPS}
  PRIMARY KEY (po_line_id),
  UNIQUE KEY uk_po_lines (po_id, line_number),
  KEY ix_po_lines_sku (sku),
  CONSTRAINT fk_po_lines_po FOREIGN KEY (po_id) REFERENCES purchase_orders (po_id) ON DELETE CASCADE
) {TABLE_OPTIONS}""",
    "shipments": f"""
CREATE TABLE IF NOT EXISTS shipments (
  shipment_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  shipment_number VARCHAR(20) NOT NULL,
  order_id BIGINT UNSIGNED NOT NULL COMMENT 'commerce.sales.orders.order_id',
  order_number VARCHAR(24) NOT NULL COMMENT 'commerce.sales.orders.order_number',
  warehouse_id INT UNSIGNED NOT NULL,
  carrier {_enum(CARRIERS)} NOT NULL,
  service_level {_enum(SERVICE_LEVELS)} NOT NULL DEFAULT 'standard',
  status {_enum(SHIPMENT_STATUSES)} NOT NULL DEFAULT 'created',
  tracking_code VARCHAR(40) NULL,
  recipient_name VARCHAR(160) NULL,
  destination_city VARCHAR(120) NOT NULL,
  destination_state VARCHAR(8) NOT NULL,
  destination_postal_code VARCHAR(16) NOT NULL,
  destination_country CHAR(2) NOT NULL,
  package_count TINYINT UNSIGNED NOT NULL DEFAULT 1,
  weight_kg DECIMAL(10,3) NOT NULL,
  shipping_cost DECIMAL(12,2) NOT NULL,
  currency CHAR(3) NOT NULL,
  items JSON NOT NULL COMMENT '[{{order_item_id, sku, quantity}}]',
  signature_required TINYINT(1) NOT NULL DEFAULT 0,
  estimated_delivery_on DATE NULL,
  shipped_at DATETIME(6) NULL,
  delivered_at DATETIME(6) NULL,{TIMESTAMPS}
  PRIMARY KEY (shipment_id),
  UNIQUE KEY uk_shipments_number (shipment_number),
  KEY ix_shipments_order_number (order_number),
  KEY ix_shipments_order_id (order_id),
  KEY ix_shipments_status (status),
  KEY ix_shipments_updated_at (updated_at),
  CONSTRAINT fk_shipments_warehouse FOREIGN KEY (warehouse_id) REFERENCES warehouses (warehouse_id)
) {TABLE_OPTIONS}""",
    "shipment_events": f"""
CREATE TABLE IF NOT EXISTS shipment_events (
  event_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  shipment_id BIGINT UNSIGNED NOT NULL,
  event_type {_enum(EVENT_TYPES)} NOT NULL,
  event_time DATETIME(6) NOT NULL,
  location VARCHAR(160) NULL,
  description VARCHAR(255) NULL,
  carrier_payload JSON NULL,{TIMESTAMPS}
  PRIMARY KEY (event_id),
  KEY ix_shipment_events_shipment (shipment_id, event_time),
  KEY ix_shipment_events_updated_at (updated_at),
  CONSTRAINT fk_shipment_events_shipment FOREIGN KEY (shipment_id)
    REFERENCES shipments (shipment_id) ON DELETE CASCADE
) {TABLE_OPTIONS}""",
}

assert tuple(TABLES_DDL) == tuple(t.name for t in MYSQL_TABLES), "DDL order must match MYSQL_TABLES"


def create_database_sql(database: str) -> str:
    return f"CREATE DATABASE IF NOT EXISTS `{database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"


def apply_statements() -> list[str]:
    return [ddl.strip() for ddl in TABLES_DDL.values()]


def drop_statements() -> list[str]:
    return [f"DROP TABLE IF EXISTS `{t.name}`" for t in reversed(MYSQL_TABLES)]
