# Automatic disposable cache cleanup

Runs inside the serialized source builder, before disk admission and before opening caches. No standalone concurrent janitor.

Only these candidates are eligible:
- build-cache/frontend/<64hex>: keep the two newest entries, remove others unused for more than seven days. Cache hits refresh directory usage time.
- build-cache/compiler/<64hex>/workspace/build: compiler output older than 14 days; source workspace and dependency junction remain.

No deletion of node/python dependency caches, compiler dependency cache, incoming packages, active application, application-backup, backup-check, constructor-update, production versions, working data, environment files or global temporary directories. References from operations JSON protect candidates. Corrupt state fails closed. Reparse points/junctions inside candidates prevent removal. Absolute targets must be within the checked cache root.

Report: operations/source-cache-cleanup.json (removed paths, freed bytes, remaining free GiB). Dry run supported by cleanup_build_cache(root,dry_run=True). If less than 4 GiB remains, build stops; no fallback deletion of backups. This policy cannot guarantee unlimited releases on a finite disk.

Watchdog backup retention is now report-only (dry_run=True); all existing backups retained. Explicit manual retention utility is unchanged and is not run by this installer.

Installer updates only agent code. It does not queue an application release or run cleanup immediately. Local filesystem tests use temporary fixtures only.
