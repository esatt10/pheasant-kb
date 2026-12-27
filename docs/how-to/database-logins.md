# Run on a login that cannot change tables

By default Pheasant's login also creates and upgrades its tables. A hosted
region can split that in two: a **migration login** that owns the tables and is
used only during a release, and a **runtime login** every service uses.

The runtime login can read and write rows. It cannot create, alter, drop or
truncate a table, turn off row security, drop the triggers that keep the audit
and usage records append-only, or become the migration login.

## Set it up

1. Turn schema changes off for the services:

   ```yaml
   storage:
     manage_schema: false
     row_security: true
   ```

2. As the migration login, make the tables and then the runtime login:

   ```bash
   export PHEASANT_MIGRATION_DATABASE_URL=postgresql://migrator:…@postgres/pheasant
   export PHEASANT_RUNTIME_DATABASE_PASSWORD=…
   python -m pheasant.deployment.database migrate --config pheasant.yaml
   python -m pheasant.deployment.database grant-runtime pheasant_runtime --config pheasant.yaml
   ```

   The migration login needs `CREATEROLE`. An administrator installs
   `pg_textsearch` once per database, as `CREATE EXTENSION` needs more than the
   migration login should hold.

3. Point the services' `PHEASANT_DATABASE_URL` at `pheasant_runtime`.

`grant-runtime` refuses the migration login itself, a superuser, and any login
that skips row security.

## Each release

Run `migrate` before starting the new version. A service that finds its tables
behind does not start and says which command to run.

A migration waits at most 10 seconds for a busy table, then steps aside and
tries again up to five times, so it never holds a queue of requests behind it.
An index left half-built by an interrupted build is reported and rebuilt.

## Each new company

A company has its own part of the search index, which only the migration login
can make:

```bash
python -m pheasant.deployment.database add-company acme --config pheasant.yaml
```

Creating the company before that is refused with this command in the message.
