# First Windows rollout after rehearsal

`package_production_kit.py` creates a private kit for one explicitly verified VM.
It uses the staged immutable artifact, existing verified PostgreSQL tools and
the completed VM report. The public repository contains no machine configuration.

Stop the old application gracefully after users finish calculations, then run
`UPDATE-PROD.cmd` as administrator. Occupied application ports block deployment;
the installer never kills an unknown existing launcher or Excel process.

Before startup, the installer verifies the candidate payload and unchanged
application source, takes a fresh read-only PostgreSQL snapshot, restores and
compares it in an isolated local cluster, and backs up application state.
New runtimes reside outside the original project. Private configuration is
copied locally; dependency directories and persistent chat, session and attachment
directories are linked to their original locations. Do not delete the original project.

The frontend serves a compiled release on its existing port. Startup checks verify
the release identity, signed administrator login, department lists and chat access.
Mutations are blocked until these checks pass. A failed candidate startup launches
the tested previous source and its rebuilt frontend. The database is never restored
automatically during this code rollback, preserving any new writes.

The foreground controller must remain running. This first rollout does not install
a reboot service, ongoing deployment scheduler, drift watcher or developer mail.
Application SMTP policy remains unchanged. A successful rehearsal or generated kit
does not mean production has been deployed: inspect `production-update-report.json`
after execution on the actual machine.

Local validation covers a native disposable PostgreSQL snapshot/restore,
application state preservation, successful startup, forced candidate exit and
previous-version fallback. None of these tests needs production connectivity.
