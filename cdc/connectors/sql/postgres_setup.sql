-- One-time PostgreSQL setup for a Debezium source (example: database "commerce",
-- instance instances/sales/commerce_pg.env). Run as a superuser (or rds_superuser):
--
--   psql -h <host> -d commerce -v cdc_password="'<secret>'" -f cdc/connectors/sql/postgres_setup.sql
--
-- Server settings (postgresql.conf / RDS parameter group), restart needed for wal_level:
--   wal_level = logical
--   max_replication_slots = <connectors + spare>      (>= 4)
--   max_wal_senders       = <slots + physical replicas + spare>
--   max_slot_wal_keep_size = 50GB   -- caps WAL kept by a stuck slot (PG13+). The slot is
--                                   -- invalidated beyond it: the connector then needs a
--                                   -- new snapshot, but the primary does not fill its disk.
--   wal_sender_timeout = 60s
-- On RDS/Aurora: rds.logical_replication = 1 and GRANT rds_replication TO cdc_debezium.

-- 1. A dedicated login with REPLICATION (not a superuser).
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'cdc_debezium') THEN
    CREATE ROLE cdc_debezium WITH LOGIN REPLICATION;
  END IF;
END $$;
ALTER ROLE cdc_debezium WITH PASSWORD :cdc_password;

-- 2. Read access for the initial / incremental snapshots.
GRANT CONNECT ON DATABASE commerce TO cdc_debezium;
GRANT USAGE ON SCHEMA sales, crm TO cdc_debezium;
GRANT SELECT ON ALL TABLES IN SCHEMA sales, crm TO cdc_debezium;
ALTER DEFAULT PRIVILEGES IN SCHEMA sales, crm GRANT SELECT ON TABLES TO cdc_debezium;

-- 3. Signal table (incremental snapshots / resnapshots, see cdcctl signal-sql) and
--    heartbeat table (heartbeat.action.query keeps the slot advancing on quiet tables).
CREATE TABLE IF NOT EXISTS public.debezium_signal (
  id   varchar(64) PRIMARY KEY,
  type varchar(32) NOT NULL,
  data text
);
CREATE TABLE IF NOT EXISTS public.debezium_heartbeat (
  id int PRIMARY KEY,
  ts timestamptz NOT NULL
);
GRANT SELECT, INSERT, UPDATE, DELETE ON public.debezium_signal, public.debezium_heartbeat TO cdc_debezium;

-- 4. Publication owned by the DBA (connector: PUBLICATION_AUTOCREATE_MODE=disabled).
--    It must contain the captured tables, the signal table (watermarks travel through the
--    stream) and the heartbeat table (its updates move the slot's confirmed LSN).
--    Adding a table later: ALTER PUBLICATION ... ADD TABLE ...; then add it to
--    TABLE_INCLUDE_LIST and send an incremental snapshot signal for it.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_publication WHERE pubname = 'cdc_sales_commerce_pg') THEN
    CREATE PUBLICATION cdc_sales_commerce_pg FOR TABLE
      sales.orders, sales.order_items, sales.payments, crm.customers,
      public.debezium_signal, public.debezium_heartbeat
      WITH (publish = 'insert, update, delete, truncate');
  END IF;
END $$;

-- 5. Replica identity. DEFAULT sends only the primary key in the "before" image of
--    updates/deletes and omits unchanged TOASTed values (> ~2 kB text/jsonb) from updates:
--    Debezium then emits the placeholder __debezium_unavailable_value, which the applier
--    keeps out of silver (it preserves the stored value). FULL sends whole rows at the
--    cost of more WAL. Use FULL for hot tables with large columns or soft-delete audits.
-- ALTER TABLE sales.orders REPLICA IDENTITY FULL;

-- Tables without a primary key cannot be upserted: give them one, or set
-- config.message.key.columns=<schema>.<table>:<col1>,<col2> on the connector.

-- Monitoring (run regularly, alert on retained_wal growth or active = false):
--   SELECT slot_name, active, confirmed_flush_lsn, wal_status,
--          pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), confirmed_flush_lsn)) AS retained_wal
--   FROM pg_replication_slots;
