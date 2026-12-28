# CrowdIntel team plan

Base: `e502c254865f44297cb6f71799989f28b6994f38`. Branch: `team/crowdintel/ci-evidence`.

## P0

- [x] Measure a clean out-of-tree GCC baseline and record the real 40/41 CTest result.
- [x] Reproduce `layer_units` and identify the exhausted daily-buy budget hidden by the sleep-based test.
- [x] Inject a monotonic clock into `ExecutionEngine`; test 249,999,999 ns vs exactly 250,000,000 ns, cooldown restart, and old/new ladder prices without a long sleep.
- [x] Replace the print-only H1–H10 gate with artifact-backed validation that fails on missing/empty metrics.
- [x] Publish CTest JUnit, sanitizer logs/JUnit, latency output/JSON, Python oracle logs, and container logs with `if: always()`.
- [x] Add job summaries with measured totals and links.

## P1

- [x] Add `scripts/verify.sh` with an out-of-tree build, JUnit, Python oracles, latency, and optional Docker mock smoke.
- [x] Split Docker build/runtime, remove in-image CTest, and run a non-root mock smoke with `--network none` and an ephemeral runtime key.
- [x] Make latency validation reject zero productive samples and emit reproducible JSON.
- [x] Measure C++ coverage in a dedicated job with explicit scope and XML/JSON artifacts.
- [x] Remove tracked build artifacts in a separate commit and verify a clean clone builds without them.

## P2 / follow-up

- [ ] Revalidate `tests/TEST_COVERAGE_AUDIT.md`; do not treat its 2025 inventory as current evidence.
- [ ] Add focused reconciliation/PnL and bounded-JSON tests if the P0/P1 gates are green.
- [ ] Document CodeQL vs functional CI and the absent historical workflow.
- [ ] Keep experimental/orphaned engines out of the default evidence universe unless explicitly enabled.

## Completion gates

1. GCC and Clang `layer_units` pass 20 consecutive runs each.
2. `scripts/verify.sh` passes from the final SHA with an out-of-tree build.
3. CI artifacts exist even on failure; validation rejects missing files, malformed XML/JSON, zero tests, and zero latency samples.
4. Final-SHA checks are green or pre-existing failures are documented with public logs.
5. PR body reports only measured numbers and links to the final SHA.
