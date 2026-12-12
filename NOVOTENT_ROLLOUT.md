# Auto calculator rollout status

Production deployment is not connected. The existing controller accepts test profiles only.

The Windows machine currently runs React development server and Python from a mutable directory. Matching source hashes does not prove that the browser loaded the corresponding lazy chunks. The POiSK display issue on that VM remains unresolved. On the real compiled release, browser checks passed for admin, sales and tester: both buttons are visible. This does not diagnose the existing VM browser.

`novotent_release.py --build` builds the frontend with explicit same-origin API configuration, labels it with the commit, and packages/validates checksums. The reusable GitHub workflow tests the backend and UI and checks POiSK in the compiled browser UI before uploading the application artifact. Application artifacts belong in the private application repository, never in this public repository.

`novotent_gateway.cjs` serves the production bundle with no dev-server cache, proxies authenticated API requests on the same origin, exposes `/__release`, blocks new business writes during maintenance, and retains previous hashed chunks for already open tabs. It reads a trusted atomic pointer supplied by the deployment adapter; it is not itself a process supervisor.

`test_novotent_artifact_runtime.py` passed on Windows with the actual packaged UI, copied application backend, native Excel and disposable PostgreSQL: successful deployment, induced failure and rollback, verified backup restoration into a separate database and application restart. No production database was used. The supplied fixture creates its own synthetic data. The optional alternate database port is restricted to two test ports.

`novotent_agent.py` downloads only successful manually dispatched runs, checks run SHA against artifact SHA, verifies every payload file and invokes the test controller. It deliberately rejects production roots: the production adapter and VM commissioning are still required. GitHub CLI credentials stay on the host.

Required integration sequence:

1. Private application CI: clean checkout, dependencies, frontend and backend tests, production build with explicit nonsecret runtime configuration, versioned artifact and manifest.
2. Laptop test environment: production static server plus Python on separate loopback ports; verify commit from served UI and backend, load lazy sales form and assert POiSK is visible for an editable sales draft.
3. Windows adapter: configuration and persistent files outside release directories, consistent PostgreSQL dump and SQLite backup API export, verified restore into disposable databases.
4. Candidate check without production writes or migrations. Schema changes require a separately tested compatible migration plan; starting the current backend may modify schema.
5. Stable proxy switches only after checks; failure restores previous application without overwriting newer business data. Preserve interactive Windows/Excel session requirements.
6. One-time VM setup and private GitHub environment approval. Deployment runner must accept only approved immutable artifacts, never arbitrary pull request commands with production credentials.

Do not enable production merely by removing the test-only guard. The real-project adapter currently validates copies of applications on the laptop and is not a production service manager.
