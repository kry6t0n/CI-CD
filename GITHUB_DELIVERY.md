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
| `constructor-check` | Compare files and test copies of Excel B/D while the current version stays online. |
| `constructor-update` | Allow a change to `backend/modules/department_inputs.py` alongside compiled assets. Verify Excel, back up database and state, recheck the run and integrity, then restart and verify. |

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
In frontend modes, backend, Excel template or dependency changes are blocked by byte comparisons.
This adapter does not migrate databases or restart backend/Excel. Frontend backups
consist of the retained compiled assets, original gateway pointer and runtime
metadata; they are separate from database/state backups.

Controller and template manifests are UTF-8, including Cyrillic filenames. Full
local validation uses the real calculator backend against disposable loopback
PostgreSQL, the actual CI artifact, a frontend switch, a controlled rollback, and
a subsequent successful frontend update. Unit tests also cover modified backend
rejection and Cyrillic control files.

## Interactive Excel worker

Run bootstrap_delivery.ps1 with a pinned toolkit revision and private repository.
Keep the application and EXCEL_WORKER_READY windows open in the Windows session.
Do not log out. Automatic boot after a VM restart is outside this setup.

Start with constructor-check. Wait for constructor-verified before requesting a fresh
constructor-update for the same branch head. The update repeats the checks.
Template changes, schema migrations and dependency updates need separate review.
The switch briefly interrupts the API. Failed startup triggers rollback of the
module and UI without overwriting live database records.

Only a fresh first attempt from an allowed actor can enter the queue.
An offline worker blocks delivery. A claimed request is never replayed after
interruption. Inspect operations/constructor-update-report.json, the running version,
the active pointer and application health before resolving an interrupted attempt.
Do not remove a running marker to force another deployment. If GitHub reporting
fails, the monitor retries the status using the saved result.
