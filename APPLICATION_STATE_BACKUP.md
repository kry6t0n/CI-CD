# Application-state backup rehearsal

`backup_application_state.py` reads a Windows calculator installation without
starting or stopping it. It saves executable application files, root dotenv
configuration, the persisted Windows session key, TZ attachments, and existing
chat SQLite databases. SQLite uses its online backup API on a read-only source
connection; WAL files are not blindly copied. The snapshots and restored chats
must pass `PRAGMA integrity_check`.

All output is created in a fresh directory outside the application. On Windows,
inheritance is removed and access is granted only to the current SID and SYSTEM.
File copies are checked for concurrent changes and hash equality. A separate
restore folder is populated from the snapshot; every restored file is rehashed.
Source file links and unconfigured external chat stores are rejected. Missing
known stores are not created; the safe report states how many were actually saved.

The snapshot includes secrets. Keep the entire backup directory and private
manifest on the host; return only `state-backup-report.json`. Nothing is sent to
GitHub or a notification service. Dependency caches (`node_modules`, virtual
environments), disposable calculation outputs, logs, and old backups are excluded.
Package locks, Python requirements, Excel templates, and application code remain
in scope.

These are independently consistent online backups, **not a coordinated snapshot
with PostgreSQL**. They do not enable production cutover. A final deployment must
pause writes and background workers before capturing all stores together. The
rehearsal restores into a fresh directory only; it never overwrites production.

The packaged runtime integration test accepts `--previous-artifact` to exercise
two stored release identities. It first induces a candidate failure and returns
to the previous package, then performs a successful deployment and restores the
previous release/data snapshot with a restart. The fixture uses loopback-only
disposable PostgreSQL and synthetic data with mail disabled. Compatibility is
proved only for the supplied pair of packages, not arbitrary future migrations.
