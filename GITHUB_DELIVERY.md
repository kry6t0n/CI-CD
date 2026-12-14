# Explicit GitHub delivery for the Windows calculator

The private application's existing `release.yml` accepts a `delivery` input when
manually dispatched. Ordinary pushes build artifacts without changing the VM.
The branch and permitted GitHub actors are held in private VM configuration.

Modes:

| Mode | Behavior |
| --- | --- |
| `check` | Download the successful CI artifact, validate hashes and compare every deployed non-frontend file; leave the served version unchanged. |
| `rehearsal` | Preserve the existing pointer and metadata, switch to the verified frontend, check signed API access, deliberately cancel, then restore and check the previous frontend. Queue a rollback notification. |
| `frontend` | Perform the verified frontend switch and retain the previous assets and restore metadata. |

Use Actions → the verified release workflow → Run workflow. Select the commissioned
branch and mode. A green build alone does not confirm VM delivery. Wait for commit
status `vm-delivery/<run ID>` to finish. This status is posted by the VM agent.

The agent runs inside the existing Windows monitor. It polls authenticated GitHub
API using GitHub CLI already commissioned on that VM. It accepts only completed
explicit requests from configured actors, the configured private repository and
branch, and the expected workflow. Request JSON cannot contain shell commands,
filesystem paths or arbitrary repository names. Old requests from before
commissioning are ignored.

The artifact SHA must match the request and successful build. A newer run causes
the old request to be refused rather than silently selecting a different release.
Backend, Excel template or dependency changes are blocked by byte comparisons.
This adapter does not migrate databases or restart backend/Excel. Frontend backups
consist of the retained compiled assets, original gateway pointer and runtime
metadata; they are separate from database/state backups.

Controller and template manifests are UTF-8, including Cyrillic filenames. Full
local validation uses the real calculator backend against disposable loopback
PostgreSQL, the actual CI artifact, a frontend switch, a controlled rollback, and
a subsequent successful frontend update. Unit tests also cover modified backend
rejection and Cyrillic control files.

This is a commissioned frontend adapter, not unattended whole-application delivery.
Backend/Excel deployment, crash recovery during interrupted delivery, and automatic
startup after a VM reboot require separate commissioning. Keep the current
working application session running until those scenarios are commissioned.
