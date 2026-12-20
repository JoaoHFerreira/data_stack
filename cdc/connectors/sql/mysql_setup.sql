-- One-time MySQL setup for a Debezium source (example: database "operations",
-- instance instances/operations/operations_mysql.env). Run as an administrator:
--
--   mysql -h <host> -u root -p < cdc/connectors/sql/mysql_setup.sql
--   (then: ALTER USER 'cdc_debezium'@'%' IDENTIFIED BY '<secret>';)
--
-- Server settings (my.cnf / RDS parameter group):
--   server_id                  = <unique, e.g. 1>    -- Debezium's SERVER_ID must differ
--   log_bin                    = mysql-bin
--   binlog_format              = ROW
--   binlog_row_image           = FULL
--   gtid_mode                  = ON                  -- lets the connector follow a failover
--   enforce_gtid_consistency   = ON
--   binlog_expire_logs_seconds = 604800              -- >= the longest connector outage you
--                                                   -- tolerate without a new snapshot
--   (RDS: call mysql.rds_set_configuration('binlog retention hours', 168);)

CREATE USER IF NOT EXISTS 'cdc_debezium'@'%' IDENTIFIED BY 'change-me';

-- SELECT: snapshots; RELOAD + LOCK TABLES: snapshot locking (FLUSH TABLES WITH READ LOCK,
-- or per-table locks on RDS); SHOW DATABASES: discovery; REPLICATION SLAVE/CLIENT: binlog.
GRANT SELECT, RELOAD, SHOW DATABASES, LOCK TABLES, REPLICATION SLAVE, REPLICATION CLIENT
  ON *.* TO 'cdc_debezium'@'%';

-- Signal table for incremental snapshots (cdcctl signal-sql); Debezium also writes its
-- snapshot watermarks into it.
CREATE TABLE IF NOT EXISTS operations.debezium_signal (
  id   VARCHAR(64) PRIMARY KEY,
  type VARCHAR(32) NOT NULL,
  data TEXT
);
GRANT INSERT, UPDATE, DELETE ON operations.debezium_signal TO 'cdc_debezium'@'%';

-- Monitoring:
--   SHOW BINARY LOGS;                      -- oldest file must stay older than the connector's position
--   SELECT * FROM performance_schema.replication_connection_status;  -- n/a for Debezium
--   cdcctl offsets <connector>              -- position Debezium will resume from
