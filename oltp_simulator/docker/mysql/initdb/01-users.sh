#!/bin/bash
# Runs once, on the first start of an empty data volume (docker-entrypoint-initdb.d).
# The application user (MYSQL_USER, ALL on MYSQL_DATABASE) is created by the image;
# here: the Debezium user (binlog reader), a read-only user for bronze extractors, and a user
# that sees the names of tables and columns but no row (the data portal): REFERENCES is the only
# right that shows columns in information_schema and lets nobody read or change a table.
# Passwords must not contain single quotes.
set -euo pipefail
mysql --protocol=socket -uroot -p"${MYSQL_ROOT_PASSWORD}" <<SQL
CREATE USER IF NOT EXISTS 'debezium'@'%' IDENTIFIED BY '${OLTP_DEBEZIUM_PASSWORD:?}';
GRANT SELECT, RELOAD, SHOW DATABASES, LOCK TABLES, REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO 'debezium'@'%';
CREATE USER IF NOT EXISTS 'bronze_reader'@'%' IDENTIFIED BY '${OLTP_READER_PASSWORD:?}';
GRANT SELECT, SHOW VIEW ON \`${MYSQL_DATABASE}\`.* TO 'bronze_reader'@'%';
CREATE USER IF NOT EXISTS 'catalog_reader'@'%' IDENTIFIED BY '${OLTP_CATALOG_READER_PASSWORD:?}';
GRANT REFERENCES ON \`${MYSQL_DATABASE}\`.* TO 'catalog_reader'@'%';
FLUSH PRIVILEGES;
SQL
