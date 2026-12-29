# Stable compiler workspace

Source preflight still clones and checks an immutable commit in isolation and runs the full frontend/backend tests. Production directories, database verification, native Excel checks and rollback are unchanged.

On a frontend artifact cache miss, the compiler now runs in `build-cache/compiler/<identity>/workspace`. The identity includes dependency declarations, the resolved isolated Node dependency directory and both build implementation files. Unchanged sources preserve timestamps and paths, allowing CRA's existing filesystem/Babel caches to be reused. Changed files are replaced by content hash, removed tracked sources are deleted individually, unexpected files and links cause rejection. The dependency link must point into the deployment's isolated Node cache. No files are copied into the running application by this step.

The compiled output is copied into the fresh candidate checkout, then packaged and verified normally. The existing final-artifact checksum receipt still protects reuse. A source build failure does not create an artifact receipt. Dependency or compiler identity changes create a cold workspace. First build after the upgrade is cold; savings apply to subsequent compatible builds. No source map or minification settings and no test selection policies have been weakened.

`operations/source-compiler-metrics.json` records actual compilation elapsed seconds, logical processor count and free disk space. These values do not include test durations. The established source progress file continues recording all deployment phases.

Local real-project benchmark: first stable build 108.59 seconds; subsequent single UI text change 55.30 seconds. This is a local workstation observation, not a VM timing promise; other concurrent tasks can affect results. Full agent suite: 161 tests, four environment-dependent skips. Windows path/link/cache handling is covered by targeted tests.

The output-cache hash still conservatively includes test sources. Arbitrary application imports could refer to them; excluding them without a verified dependency graph risks stale production output. That proposed optimization has deliberately not been enabled.
