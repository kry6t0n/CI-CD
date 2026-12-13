# Windows PostgreSQL 13 backup verification

`verify_database_backup.py` is a separate commissioning check, not a deployment.
It uses a read-only repeatable-read transaction and an exported snapshot shared
with `pg_dump`, then restores into a fresh portable PostgreSQL 13 cluster on an
ephemeral loopback port. No Windows service is installed. The existing application
is not stopped, reconfigured, or switched.

The source database is never a restore target. Only the fresh cluster receives
writes. Table contents are compared with length-framed SHA-256 hashes of sorted
JSON rows; column definitions, indexes, and constraints are compared as well.
Restore errors or comparison differences fail the check.

The backup directory has inheritance disabled and grants access to the current
Windows SID and SYSTEM only. The loopback cluster uses a fresh random SCRAM
password. The cluster is stopped after verification; its files and the database
dump remain in the private backup workspace for inspection. Do not send or commit
that workspace, database dumps, or raw server logs. Only `backup-report.json` is
intended to be returned to the developer.

This is **not yet a complete deployment backup**: database roles and grants are
not restored, and SQLite chats, attachments, configuration, and the previous
application version are not covered. It does not commission production switching.
An online snapshot is suitable for this isolated verification; final deployment
requires an application-wide write pause and a consistent backup of all stores.

The portable server is packaged locally from the official PostgreSQL 13 Windows
distribution; binaries, generated host configuration, and backups are excluded
from the public repository. A manifest checks packaged file hashes before use.
Before initialization the verified binaries are copied into a versioned ASCII
path under the deployment root's `tools` directory. PostgreSQL 13 bootstrap was
observed to fail with an invalid UTF-8 byte sequence when its installation path
contained Cyrillic characters. Cached binaries are rehashed before reuse; a
modified cache is rejected. This copy does not install a PostgreSQL service.

For a synthetic native integration test, set `BACKUP_NATIVE_TEST_SERVER` to a
prepared, marked portable server folder and run:

```powershell
python -m unittest test_verify_database_backup -v
```

The test starts two temporary clusters, creates synthetic source rows, verifies
the actual dump/restore, then stops both clusters. It never reads project dotenv
files or existing databases.
