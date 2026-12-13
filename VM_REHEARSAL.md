# Windows candidate rehearsal

The rehearsal reads previously verified PostgreSQL and application snapshots plus
a staged GitHub artifact. It never opens a production database connection or
starts code from the working application directory. Runtime copies receive no
production dotenv configuration or session secret.

A fresh portable PostgreSQL 13 cluster is created under a private, marked
workspace and listens on a random loopback port with a random SCRAM password.
The verified dump is restored there. Previous and candidate backend copies share
that isolated database and a copied SQLite chat database, so the previous code
is checked after the candidate has used the copied stores. Mail is disabled.

The Python child rejects every psycopg2 DSN or configuration except the exact
rehearsal database endpoint. Python socket connect/connect_ex are restricted to
that endpoint as well. Backend and gateway listeners bind to loopback only;
working web, API and PostgreSQL ports are excluded. No service or nginx setting
is changed.

The gateway first serves the previous build and backend, then the candidate.
Checks cover signed login, seven department list operations, the state matrix,
and copied chats. The candidate process is deliberately stopped. Its failed
health response triggers a return to the previous pointer, followed by the same
UI/API checks. Created application, gateway and PostgreSQL processes are stopped
in cleanup. Original snapshot hashes are checked again after the exercise.

The previous frontend is a clean saved build whose source hashes must match
the VM snapshot (with text CRLF/LF normalization). This proves a repeatable
previous build, not preservation of the old running development-server cache.
The kit fails before startup if those source hashes do not match. Pair-specific
tests do not prove rollback across arbitrary future database migrations.

Only `vm-rehearsal-report.json` should leave the host. The workspace contains
copied business data and temporary test credentials and stays private. PostgreSQL
and application snapshots are still separate online captures; this exercise does
not authorize or enable production switching or replace the final coordinated
backup/write-pause requirement.
