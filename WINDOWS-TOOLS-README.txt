WINDOWS VM: ONE-TIME PREPARATION

1. Copy and unpack this entire kit into a separate folder on the VM.
2. Double-click SETUP-WINDOWS.cmd. Do not run the old application updater.
   Git for Windows must be installed for GitHub HTTPS credential setup. Select
   "Git from the command line and also from 3rd-party software" in its installer.
3. If GitHub login is requested, finish the device login yourself in your browser.
   Do not send the device code, password or a token to chat.
4. Send installation-report.json from this kit folder.

What it does:
- Prepares portable GitHub CLI in C:\NovotentDeploy\tools.
- Checks the GitHub ZIP against the upstream release SHA-256 digest.
- Reads only PostgreSQL versions and database sizes via the existing application
  Python and .env_global. Connections enforce read-only mode and short timeouts.
- Locates an existing matching PostgreSQL client under Program Files, or downloads
  the matching official EDB binary archive. The ZIP is read with HTTPS ranges:
  only command-line executables, DLLs and licenses are retrieved/extracted.
  No PostgreSQL server or database is installed.
- PostgreSQL 13 uses the official archived 13.23 client. When that client is bundled
  with the kit, its files are installed offline after package checksum validation.
- Saves local tool paths outside the application. System PATH is not changed.

This does not install or enable production deployment. It does not stop the
application, replace its configuration, modify database data/schema, or restore
any database. This is a prerequisite stage for commissioning the deployment agent.

Report contains only tool readiness, database server versions/sizes and errors
by type. Connection addresses, passwords, usernames and business records are
not included. GitHub credentials stay with gh on the VM.

Sources:
https://github.com/cli/cli/releases/tag/v2.107.0
https://www.postgresql.org/download/windows/
https://www.enterprisedb.com/download-postgresql-binaries
