#!/usr/bin/env bash
# Reproducible offline/mock verification. Builds never live inside the repo.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_ROOT="${CROWDINTEL_WORK_ROOT:-${TMPDIR:-/tmp}/crowdintel-verify}"
BUILD_DIR="${CROWDINTEL_BUILD_DIR:-$WORK_ROOT/build}"
ARTIFACT_DIR="${CROWDINTEL_ARTIFACT_DIR:-$ROOT/artifacts/verify}"
SECP_ROOT="${SECP256K1_ROOT:-$WORK_ROOT/secp256k1}"
SECP_COMMIT="6e2c8bc4ecdc6e71dbe7a368f360d8d453ce435d"
PYTHON="${PYTHON:-python3}"
NETWORK="${CROWDINTEL_NETWORK:-OFF}"
BUILD_TYPE="${CROWDINTEL_BUILD_TYPE:-Release}"
WITH_DOCKER="${CROWDINTEL_DOCKER_SMOKE:-0}"
JOBS="${CROWDINTEL_JOBS:-$(nproc)}"

case "$NETWORK" in ON|OFF) ;; *) echo "CROWDINTEL_NETWORK must be ON or OFF" >&2; exit 2 ;; esac
mkdir -p "$WORK_ROOT" "$ARTIFACT_DIR"
BUILD_DIR="$(realpath -m "$BUILD_DIR")"
case "$BUILD_DIR" in "$ROOT"|"$ROOT"/*) echo "build directory must be outside the repository" >&2; exit 2 ;; esac

if [[ -f "$SECP_ROOT/build/lib/libsecp256k1.a" && -f "$SECP_ROOT/include/secp256k1.h" && -e "$SECP_ROOT/.git" ]] &&
   [[ "$(git -C "$SECP_ROOT" rev-parse HEAD 2>/dev/null)" == "$SECP_COMMIT" ]]; then
  :
else
  if [[ -e "$SECP_ROOT" && ! -e "$SECP_ROOT/.git" ]]; then
    echo "existing secp256k1 root is not a git checkout; cannot validate pinned revision" >&2
    exit 2
  fi
  if [[ ! -e "$SECP_ROOT/.git" ]]; then
    git clone --filter=blob:none https://github.com/bitcoin-core/secp256k1.git "$SECP_ROOT"
  fi
  git -C "$SECP_ROOT" checkout --detach "$SECP_COMMIT"
  test "$(git -C "$SECP_ROOT" rev-parse HEAD)" = "$SECP_COMMIT"
  cmake -S "$SECP_ROOT" -B "$SECP_ROOT/build" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
    -DSECP256K1_ENABLE_MODULE_RECOVERY=ON \
    -DSECP256K1_BUILD_BENCHMARK=OFF -DSECP256K1_BUILD_TESTS=OFF \
    -DSECP256K1_BUILD_EXHAUSTIVE_TESTS=OFF
  cmake --build "$SECP_ROOT/build" -j"$JOBS"
fi

"$PYTHON" - <<'PY'
import sys
print(f"Python oracle runtime: {sys.version.split()[0]} (standard library only)")
PY

START_NS="$(date +%s%N)"
{
  date -u +'%Y-%m-%dT%H:%M:%SZ'
  uname -a
  "${CC:-cc}" --version | sed -n '1p'
  "${CXX:-c++}" --version | sed -n '1p'
  cmake --version | sed -n '1p'
  ninja --version
  nproc
  git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown
  git -C "$ROOT" branch --show-current 2>/dev/null || echo unknown
  printf 'network=%s build_type=%s build_dir=%s\n' "$NETWORK" "$BUILD_TYPE" "$BUILD_DIR"
} >"$ARTIFACT_DIR/environment.log" 2>&1

CMAKE_ARGS=(-S "$ROOT/core" -B "$BUILD_DIR" -G Ninja
  -DCMAKE_BUILD_TYPE="$BUILD_TYPE" -DCROWDINTEL_CPU_TARGET=portable
  -DCROWDINTEL_NETWORK="$NETWORK" -DCROWDINTEL_LTO=OFF
  -DSECP256K1_ROOT="$SECP_ROOT")
if [[ "${CROWDINTEL_COVERAGE:-0}" == 1 ]]; then
  CMAKE_ARGS+=(-DCROWDINTEL_COVERAGE=ON)
fi
cmake "${CMAKE_ARGS[@]}" 2>&1 | tee "$ARTIFACT_DIR/configure.log"
cmake --build "$BUILD_DIR" -j"$JOBS" 2>&1 | tee "$ARTIFACT_DIR/build.log"

ctest --test-dir "$BUILD_DIR" --output-on-failure \
  --output-junit "$ARTIFACT_DIR/ctest.xml" 2>&1 | tee "$ARTIFACT_DIR/ctest.log"

"$PYTHON" -m unittest discover -s "$ROOT/tests/scripts" -p 'test_*.py'

"$PYTHON" "$ROOT/python_oracle/twap.py" --verify-scaling \
  >"$ARTIFACT_DIR/oracle-twap.log" 2>&1
"$PYTHON" "$ROOT/python_oracle/test_cross_validation.py" \
  >"$ARTIFACT_DIR/oracle-cross.log" 2>&1
"$PYTHON" "$ROOT/python_oracle/test_comprehensive_validation.py" \
  >"$ARTIFACT_DIR/oracle-comprehensive.log" 2>&1

# Public fixture token; no credential or venue connection is used.
export BOT_TOKEN_ID=71321045679252212594626395510336467040167069592778062791519851593659551227755
"$BUILD_DIR/bin/latency_bench" --json "$ARTIFACT_DIR/latency.json" \
  >"$ARTIFACT_DIR/latency.txt" 2>&1
"$PYTHON" "$ROOT/tests/benchmarks/check_latency.py" "$ARTIFACT_DIR/latency.txt" \
  >"$ARTIFACT_DIR/latency-check.log" 2>&1

if [[ "$WITH_DOCKER" == 1 ]]; then
  "$ROOT/scripts/docker_smoke.sh" --build --artifact-dir "$ARTIFACT_DIR/container"
fi

END_NS="$(date +%s%N)"
"$PYTHON" - "$ARTIFACT_DIR" "$START_NS" "$END_NS" <<'PY'
import json, pathlib, sys, xml.etree.ElementTree as ET
out = pathlib.Path(sys.argv[1])
root = ET.parse(out / "ctest.xml").getroot()
suite = root if root.tag == "testsuite" else root.find(".//testsuite")
latency = json.loads((out / "latency.json").read_text())
summary = {
    "schema": 1,
    "duration_seconds": (int(sys.argv[3]) - int(sys.argv[2])) / 1e9,
    "ctest": {key: int(suite.attrib.get(key, "0")) for key in
              ("tests", "failures", "errors", "skipped", "disabled")},
    "latency": {item["label"]: {"count": item["count"], "p50_ns": item["p50"],
                                "p99_ns": item["p99"]} for item in latency["metrics"]},
}
(out / "verify-summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print(json.dumps(summary, indent=2))
PY
