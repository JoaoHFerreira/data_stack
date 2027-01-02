# portal/database: people and roles

The portal's own tables: who signed in, and which role they have. The page *People and roles* uses them
([how to switch it on](../README.md#people-and-roles)). Why they look like this: [the design](../../docs/detailed-todo/portal-database.md).

Only the id and the name of a person are kept, no e-mail address. **Nobody except the owner signs in to a portal with this
database until two [decisions](../../docs/CHECKLIST.md#decisions) are built:** who sees the list of roles, and when a name goes. The tests invent every person.

| File | What |
|---|---|
| `users.sql` | makes the database `portal` and its two users |
| `changes/0001_....sql` | the tables, in numbered files. Each runs once. A file that has run is never edited: a change is a new file |
| `changes/0002_....sql` | an admin is always admin of every domain; the server may read which files have run |
| `backup.sh`, `restore.sh` | everything in one file, and back |

| User | May |
|---|---|
| `portal_owner` | change the tables. Its password is only for the commands on this page |
| `portal_app` | the server: read, add a person or a role, change a name, say that somebody left, end a role. It deletes nothing |

**An ended role stays ended.** The database refuses every update of it, whoever asks, and the server can delete nothing. A role that is given
again is a new row. `portal_owner` could still delete a row or switch this rule off, because it owns the tables: so its password is not for the
server, and nobody uses it for daily work.

## Make the database

It needs a PostgreSQL 16 of your own, never the one that plays the company (`commerce`). The commands of PostgreSQL find it with `PGHOST`
and `PGPORT`. Both passwords are made now, and are only in the environment:

```bash
export PORTAL_OWNER_PASSWORD="$(openssl rand -hex 24)" PORTAL_DATABASE_PASSWORD="$(openssl rand -hex 24)"
psql --username postgres --file portal/database/users.sql
PORTAL_DATABASE=postgresql://localhost:5432/portal uv run --directory portal/server portal-database
```

The last command also brings an older database up to date, and can run again at any time. A file that fails leaves nothing behind. It
stops when a file that has run was edited, or when the database is newer than the files. An address with a password in it is refused, and so is
a database on another computer without `sslmode=verify-full`.

## Make a backup

```bash
PGPASSWORD="$PORTAL_OWNER_PASSWORD" portal/database/backup.sh portal-$(date +%F).backup
```

**The file has names of people in it.** Keep it where only the one who answers for the portal can read it, never in Git, and delete it after 30
days. No job does this yet, because the portal is not deployed.

## Restore a backup

**A backup also brings back access that was taken away after it was made.** So the portal stays closed until somebody has looked:

1. Stop the portal.
2. Make an empty database on a new server, with `users.sql` as above. Do not run `portal-database`: the backup has the tables.
3. `PGPASSWORD="$PORTAL_OWNER_PASSWORD" portal/database/restore.sh portal-2027-01-31.backup`. It restores all or nothing, and refuses a database
   that already has the tables.
4. Run `portal-database`, in case the backup is older than the files.
5. **An admin compares every open role** with what they know, and ends those that were taken away after the time of the backup. Also
   everybody who left since then, and later the keys of applications.
6. Start the portal.

## When the last admin is gone

Nobody can give roles any more, and nobody could say in the portal that this person left. Find their number, then say it as `portal_owner`:

```bash
PGPASSWORD="$PORTAL_OWNER_PASSWORD" psql --username portal_owner --dbname portal \
  --command "SELECT person_id, name FROM portal.person JOIN portal.role_grant USING (person_id) WHERE role = 'admin' AND taken_at IS NULL"
```

```sql
UPDATE portal.person SET left_at = now() WHERE person_id = 1;
```

Somebody who left does not count as admin. Now `PORTAL_FIRST_ADMIN` works again: put the id of the new admin there, start the portal, and let
them sign in.

## When somebody was marked as left by mistake

The same way, as `portal_owner`:

```sql
UPDATE portal.person SET left_at = NULL WHERE person_id = 1;
```

Roles that the portal ended stay ended, and an admin gives them again. A role that was still open, as after the line of the chapter before, counts
again.

## Stop using it

Start the portal without the settings `PORTAL_DATABASE`, `PORTAL_DATABASE_PASSWORD` and `PORTAL_FIRST_ADMIN`. **The names stay in the database**
and in the backups until somebody deletes both.
