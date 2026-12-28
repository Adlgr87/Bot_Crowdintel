# CrowdIntel CI evidence changes

## Behavior and correctness

- Added an optional monotonic clock to `EngineLayers`/`ExecutionEngine`; production still uses `steady_clock`.
- Reworked `layer_units` shock acceptance to use the injected clock, exact cooldown boundaries, cooldown restart, and old/new ladder price checks.
- Fixed the fixture's exhausted daily-buy budget, which was the actual reason the post-cooldown order failed.

## Benchmark truthfulness

- Prevented the latency fixture from exhausting its daily-buy budget.
- Required 10,000/10,000 productive batches for each engine path.
- Rejected missing, zero, and non-finite timing samples.
- Added JSON output with raw samples, statistics, command, compiler, hardware concurrency, and iteration metadata.

## CI and public evidence

- Replaced the print-only H1–H10 gate with `scripts/validate_evidence.py`, which parses current-run artifacts and fails closed.
- Added CTest JUnit for GCC, Clang, offline, ASan+UBSan, TSan, and coverage builds.
- Added always-uploaded oracle, latency, sanitizer, container, and coverage artifacts plus a job summary.
- Added a GCC gcov coverage job with XML/JSON and an explicit `core/` scope.
- Added `scripts/verify.sh` for one-command out-of-tree verification.
- Split Docker build/runtime, removed in-image tests, and added a non-root `--network none` mock smoke with a runtime-generated key and loopback `/health` probe.
- Made Python oracle imports/replay paths repository-relative and stabilized timing without changing thresholds.
- Synchronized the gateway-cancel test fixture so TSan can observe completion safely.

## Repository hygiene

- Ignored `artifacts/` and all root build directories in Docker/Git.
- Removed 1,266 tracked build files in a separate commit; no source was removed.

## Deliberate limitations

- TSan could not link locally because the host lacks `libtsan.so.2.0.0`; the CI TSan job remains required.
- Latency salts use OS CSPRNG entropy, so the JSON seed is `null` rather than fabricated.
- GCC 16's gcov emitted known negative-hit counts; gcovr warns and ignores only that tool bug.
- The comprehensive Python oracle originally had machine-specific paths and load-sensitive timing; paths are now relative and timing uses warmup/100,000 samples with unchanged thresholds (10/10 local runs passed).
- No live/network bot execution, venue credentials, deployment environment, order, or financial configuration was used.
