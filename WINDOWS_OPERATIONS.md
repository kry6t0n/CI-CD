# Windows startup and developer alerts

The private operations kit commissions Task Scheduler under the same Windows
account that passed the production rehearsal. The account password is entered
locally with `Get-Credential`, passed to Task Scheduler in memory, and never
included in files, reports or Git. Changing that account password later requires
updating the scheduled task credentials.

Before registering the boot supervisor, a temporary password-logon task creates a
new Excel workbook, calculates a formula, saves and reopens it. Only Excel processes
recorded by that probe are eligible for cleanup. Failure leaves the existing
application running and enables monitoring and alerts only, without unattended
application startup. Microsoft documents
limitations of Office in noninteractive applications:
https://support.microsoft.com/en-us/visio/considerations-for-server-side-automation-of-office

The permanent task has boot and logon triggers, ignores duplicate instances,
has no execution time limit, and restarts the supervisor after an unexpected exit.
A file lock also prevents concurrent supervisors. A healthy existing application
is observed without terminating or adopting ownership of its process. After its
ports become free, the supervisor checks Excel and starts the approved runtime.
Unexpected occupied ports cause an alert, never indiscriminate termination.

Program source, compiled frontend, Excel templates and configuration are monitored
against a private approved baseline every 30 seconds. Live databases, chats,
attachments, dependency caches and generated files are excluded. Changes are
reported with before/after hashes, sizes and bounded redacted textual differences.
The monitor cannot attribute the human who made a change. Files are never repaired
automatically. A failed installation retry cannot silently bless changed files.

Developer alerts use the existing SMTP settings but are independent of business
mail switches. Verified SSL or STARTTLS is required. One installation test message
is queued. Failure, rollback and file-change alerts use a durable private SQLite
outbox with retries and stable Message-IDs. SMTP acceptance is reported separately
from inbox delivery; a lost connection after acceptance can still cause duplicate
delivery on retry. A machine that is powered off cannot send its own outage alert.

New deployment controllers enqueue failure and rollback events without blocking
rollback if notification storage fails. Existing legacy controller report paths
are discovered read-only and observed for failures. Approved deployments refresh
the runtime baseline. Existing standalone installers without the operations hook
must not be used for unattended future deployments.

An optional frontend-only patch validates that all backend and other unchanged
payload files match the new release, verifies compiled asset hashes, and switches
the gateway pointer atomically. A failed health check restores the previous
pointer. Backend and database state are not changed. Frontend and backend commit
identities are recorded separately.

Installation does not reboot the VM. The post-reboot checker requires an actual
boot after installation, a recent supervisor heartbeat, a healthy served version,
and a successful startup Excel probe from that boot. Until that report passes,
startup is configured but a real reboot is not verified.
