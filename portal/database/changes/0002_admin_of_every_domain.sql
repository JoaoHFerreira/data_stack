-- An admin of one domain could give themselves a role in every other one, so admin is only for all of them.
ALTER TABLE portal.role_grant ADD CONSTRAINT admin_of_every_domain CHECK (role <> 'admin' OR domain = '*');

-- The server compares this list with its files, and stays closed for people when they differ.
GRANT SELECT ON portal.schema_change TO portal_app;
