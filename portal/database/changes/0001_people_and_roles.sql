-- Who signs in, and what they may do. Why it looks like this: docs/detailed-todo/portal-database.md.

CREATE TABLE portal.person (
  person_id   bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  subject     text NOT NULL UNIQUE CHECK (subject <> ''),  -- the id that the sign-in gives; a name can change
  name        text NOT NULL CHECK (name <> ''),            -- read again at each sign-in
  first_seen  timestamptz NOT NULL DEFAULT now(),
  left_at     timestamptz                                  -- set: may not come in. The row stays for the history
);

CREATE TABLE portal.role_grant (
  grant_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id   bigint NOT NULL REFERENCES portal.person,
  role        text NOT NULL CHECK (role IN ('reader', 'builder', 'approver', 'admin')),
  domain      text NOT NULL DEFAULT '*' CHECK (domain <> ''),  -- a folder of analytics/tables; '*' is every domain
  granted_by  bigint REFERENCES portal.person,                 -- empty: the first admin, from the settings
  granted_at  timestamptz NOT NULL DEFAULT now(),
  taken_by    bigint REFERENCES portal.person,
  taken_at    timestamptz,                                     -- set: does not count any more
  CHECK (num_nulls(taken_by, taken_at) IN (0, 2)),
  CHECK (taken_at >= granted_at)
);
CREATE UNIQUE INDEX one_open_grant ON portal.role_grant (person_id, role, domain) WHERE taken_at IS NULL;

-- An ended role stays ended, for every user: giving it again is a new row.
CREATE FUNCTION portal.keep_ended_roles() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.taken_at IS NOT NULL THEN
    RAISE EXCEPTION 'this role has ended and cannot change';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER keep_ended_roles BEFORE UPDATE ON portal.role_grant
  FOR EACH ROW EXECUTE FUNCTION portal.keep_ended_roles();

-- The server cannot delete, and cannot write a time or an end into a new row: the database does the first, and a role ends by an update.
GRANT USAGE ON SCHEMA portal TO portal_app;
GRANT SELECT, INSERT (subject, name), UPDATE (name, left_at) ON portal.person TO portal_app;
GRANT SELECT, INSERT (person_id, role, domain, granted_by), UPDATE (taken_by, taken_at) ON portal.role_grant TO portal_app;
