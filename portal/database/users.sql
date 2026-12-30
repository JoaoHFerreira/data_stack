-- The database of the portal and its two users. Run it once with psql, as a user that may create both (README.md).
-- The passwords come from the environment, so they are in no file and in no command.
\set ON_ERROR_STOP on
\set ECHO none
\getenv owner_password PORTAL_OWNER_PASSWORD
\getenv app_password PORTAL_DATABASE_PASSWORD

-- portal_owner has the tables and changes them. The server is portal_app, which owns nothing.
CREATE ROLE portal_owner LOGIN PASSWORD :'owner_password';
CREATE ROLE portal_app LOGIN PASSWORD :'app_password';
CREATE DATABASE portal OWNER portal_owner;
REVOKE ALL ON DATABASE portal FROM PUBLIC;
GRANT CONNECT ON DATABASE portal TO portal_app;
