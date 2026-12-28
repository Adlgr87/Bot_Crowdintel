# CrowdIntel CI evidence audit

Measurement date: 2026-12-28. Scope: offline/mock only; no venue requests, orders, deployment credentials, or `infra/deploy/canary.env`.

## Baseline identity and environment

| Item | Measured value |
|---|---|
| Repository | `Adlgr87/Bot_Crowdintel` |
| Base branch / SHA | `main` / `e502c254865f44297cb6f71799989f28b6994f38` |
| Worker branch at measurement | `team/crowdintel/ci-evidence` (created from the same SHA) |
| Host / kernel | Fedora 45, Linux 6.3.11-300.fc45.x86_64 |
| CPU / memory | 12 logical CPUs, 31 GiB RAM |
| Compiler | GCC 16.2.1; Clang 23.1.8 also available |
| Build tools | CMake 4.3.0, Ninja 1.13.2 |
| Pinned crypto dependency | libsecp256k1 `6e2c8bc4ecdc6e71dbe7a368f360d8d453ce435d`, built outside the repo with recovery enabled |
| Network mode | `CROWDINTEL_NETWORK=OFF` (offline build) |

## Baseline commands and results

All build output was written outside the repository under `$TMPDIR/crowdintel-build-baseline`.

```bash
cmake -S core -B "$TMPDIR/crowdintel-build-baseline" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DCROWDINTEL_CPU_TARGET=portable \
  -DCROWDINTEL_NETWORK=OFF -DCROWDINTEL_LTO=OFF \
  -DSECP256K1_ROOT="$TMPDIR/crowdintel-deps/secp256k1"
cmake --build "$TMPDIR/crowdintel-build-baseline" -j12
ctest --test-dir "$TMPDIR/crowdintel-build-baseline" \
  --output-on-failure --output-junit "$TMPDIR/crowdintel-build-baseline/ctest.xml"
```

| Metric | Baseline result |
|---|---|
| Configure + compile | exit 0, 57 s |
| CTest | exit 8, 40/41 passed, 1 failed, 0 skipped, 2.17 s |
| Failed target | `layer_units` |
| Repeated `test_layers` | 10/10 consecutive runs failed the same assertion |
| JUnit | valid CTest XML; `tests=41`, `failures=1`, `disabled=0`, `skipped=0` |

The failing assertion was `after the cooldown the gate adapts: flow resumes at new prices` (`tests/unit/test_layers.cpp:833`). The test slept 300 ms but left `max_daily_buy_volume_usd` at its 50 USD default. The first accepted order consumed that budget, so the post-cooldown order returned `RISK_REJECTED`; the wall-clock sleep was not isolating cooldown state. The regression test now injects the monotonic clock and gives the fixture an explicit budget.

## Baseline oracle and latency checks

```bash
python3 python_oracle/twap.py --verify-scaling
python3 python_oracle/test_cross_validation.py
python3 python_oracle/test_comprehensive_validation.py
BOT_TOKEN_ID=<public test token> "$TMPDIR/crowdintel-build-baseline/bin/latency_bench"
python3 tests/benchmarks/check_latency.py "$TMPDIR/crowdintel-build-baseline/latency.txt"
```

| Check | Baseline result |
|---|---|
| TWAP scaling oracle | exit 0 |
| C++/Python cross-validation | exit 0 |
| Comprehensive canary oracle | exit 0, 110/110 checks |
| Latency benchmark process | exit 0, 6 s |
| Latency checker | exit 0, but invalid evidence: 0/10000 productive batches in all three engine paths and `mean=-nan` |

The baseline latency gate was a false green: missing/empty samples produced zero-valued metrics that were accepted. This PR makes zero productive samples a hard failure and records benchmark metadata/samples.

## Pre-existing CI findings

- `.github/workflows/ci.yml` printed H1–H10 success messages without executing checks.
- CTest did not emit or upload JUnit; sanitizer, latency, oracle, and container logs were not retained as artifacts.
- `Dockerfile.prod` ran the full suite inside the image build and the container job supplied a hard-coded test private key.
- 1,266 build files were tracked across `build_clang/`, `build-asan-ubsan/`, and `build-tsan/`.
- `ci-cd-and-optimize.yml` is not present in the `main` tree; CodeQL Scheduled runs are static analysis, not functional CI.

## After-fix local evidence

All commands below were executed on the worker branch before the final push.

| Check | Result |
|---|---|
| GCC `scripts/verify.sh` | exit 0; 41/41 CTest; 47.83 s total; JUnit written |
| Clang `scripts/verify.sh` | exit 0; 41/41 CTest; 38.05 s total; JUnit written |
| GCC `layer_units` repetitions | 20/20 passed |
| Clang `layer_units` repetitions | 20/20 passed |
| ASan+UBSan CTest | exit 0; 41/41 passed; JUnit/log retained |
| TSan local | **BLOQUEADO**: GCC 16.2.1 link failed because `/usr/lib64/libtsan.so.2.0.0` is absent; CI remains mandatory |
| Python oracles | TWAP scaling, cross-validation, and comprehensive 110/110 passed |
| Comprehensive oracle repetitions | 10/10 consecutive runs passed after portability/timing fixes; thresholds unchanged |
| Latency after fix | 10,000/10,000 productive batches in all three engine paths; all existing p50 budgets passed |
| Latency JSON | 7 metrics, 70,000 raw samples, compiler/hardware/iteration metadata |
| C++ coverage | gcovr 8.3; 4,941/6,533 `core/` lines = 75.63%; 58 files; XML + JSON |
| Coverage tool limitation | GCC 16 gcov emitted known negative-hit counts (GCC bug 68080); gcovr warned and ignored only those parse errors |
| Docker mock smoke | exit 0; user `10001:10001`, network `none`, `BOT_TICKS=1`, loopback `/health` HTTP 200; image built locally in 444.3 s |
| Clean source archive | `git archive` of the final local SHA contained no build directories; out-of-tree `scripts/verify.sh` passed 41/41 and all gates on rerun |

The comprehensive Python oracle initially exposed two pre-existing portability
problems: machine-specific absolute paths reduced the suite to 105 checks on a
clean runner, and a 1 μs fee p99 check was sensitive to interpreter dispatch and
sample count. Paths are now repository-relative, exact fee-table constants avoid
redundant rounding, and the timing loops use warmup plus 100,000 samples. Every
threshold is unchanged; 10/10 local runs passed after the fix.

## CI rounds and fixes

1. [Run 52290216078](https://github.com/Adlgr87/Bot_Crowdintel/actions/runs/52290216078)
   failed on the absolute replay path (102–105/105 checks depending on variant)
   and a TSan race in `test_gateway_cancel`'s fake client. Commits `21a286b` and
   `45f61e9` fixed the paths/timing and publish/acquire ordering respectively.
2. [Run 52295450300](https://github.com/Adlgr87/Bot_Crowdintel/actions/runs/52295450300)
   and [run 52295461968](https://github.com/Adlgr87/Bot_Crowdintel/actions/runs/52295461968)
   passed Clang, offline, ASan+UBSan, TSan, coverage, and container jobs. GCC
   release exposed two workflow bugs: YAML parsed the unquoted token as a number,
   and CTest resolved a relative JUnit path after changing into the build
   directory. The token is now quoted and JUnit paths are absolute; the
   artifact-backed gate correctly failed on the missing evidence.
3. Final-SHA checks: pending the next push.

Representative GCC latency p50 values from the verified run: pool decision
337 ns, layered decision 479 ns, inline sign+submit 27,522 ns, isolated signature
27,365 ns, pool lookup 78 ns. These are CPU-only smoke measurements, not network
or production SLOs. The benchmark seed is explicitly `null` because salts come
from the OS CSPRNG.

## Public CI evidence

Pending final SHA and run URLs. Only checks and artifacts from the final PR SHA
will be listed here.
