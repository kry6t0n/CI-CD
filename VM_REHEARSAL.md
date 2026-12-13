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
copied chats and two native Excel calculations on the restored database. The
candidate's saved calculation must remain readable after rollback. Only Excel
instances created by rehearsal App constructors are tracked; pre-existing Excel
PIDs are rejected, and cleanup requires both the recorded creation time and the
Excel executable name to match. The candidate process is deliberately stopped. Its failed
health response triggers a return to the previous pointer, followed by the same
UI/API checks. Created application, gateway and PostgreSQL processes are stopped
in cleanup. Original snapshot hashes are checked again after the exercise.

The previous frontend uses a saved build if its source hashes match the snapshot
(with text CRLF/LF normalization). Otherwise it is rebuilt from the actual copied
snapshot sources. The installed dependency cache is copied into the private
runtime only if its package lock matches; stale build caches and links are rejected.
No npm installation or network access is used. The Node build process and its
children preload a guard denying TCP, TLS, UDP and DNS connections. Production
dotenv settings are not copied or inherited. Rebuilt sources receive a labelled
source-hash identity; they are not falsely attributed to a known Git commit.
This proves a repeatable previous build, not preservation of the old running
development-server cache. Pair-specific tests do not prove rollback across
arbitrary future database migrations.

Only `vm-rehearsal-report.json` should leave the host. The workspace contains
copied business data and temporary test credentials and stays private. The report
also contains a read-only ownership inspection of the working web/API processes
for a subsequent deployment; that inspection changes no process. PostgreSQL
and application snapshots are still separate online captures; this exercise does
not authorize or enable production switching or replace the final coordinated
backup/write-pause requirement.
