#!/usr/bin/env bash
# Build (optionally) and smoke the production image in mock/offline mode.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="crowdintel:ci"
ARTIFACT_DIR="$ROOT/artifacts/container"
DO_BUILD=0
while (($#)); do
  case "$1" in
    --build) DO_BUILD=1; shift ;;
    --image) IMAGE="$2"; shift 2 ;;
    --artifact-dir) ARTIFACT_DIR="$2"; shift 2 ;;
    *) echo "usage: $0 [--build] [--image NAME] [--artifact-dir DIR]" >&2; exit 2 ;;
  esac
done
mkdir -p "$ARTIFACT_DIR"

if ((DO_BUILD)); then
  docker build --pull --progress=plain --file "$ROOT/infra/docker/Dockerfile.prod" \
    --tag "$IMAGE" "$ROOT" 2>&1 | tee "$ARTIFACT_DIR/docker-build.log"
fi

USER_ID="$(docker image inspect "$IMAGE" --format '{{.Config.User}}')"
if [[ "$USER_ID" != "10001:10001" ]]; then
  echo "FAIL image user is $USER_ID, expected 10001:10001" >&2
  exit 1
fi

KEY="$(openssl rand -hex 32)"
COMMON=(--network none --read-only --tmpfs /app/data:uid=10001,gid=10001
  -e TERM=xterm -e BOT_MODE=mock -e BOT_PRIVATE_KEY_HEX="$KEY"
  -e BOT_TOKEN_ID=71321045679252212594626395510336467040167069592778062791519851593659551227755
  -e BOT_STATE_FILE=/app/data/daily_state.bin -e BOT_METRICS_PORT=0)
NAME="crowdintel-smoke-$$"
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  unset KEY
}
trap cleanup EXIT

set +e
docker run --rm --name "$NAME" "${COMMON[@]}" -e BOT_TICKS=1 "$IMAGE" \
  >"$ARTIFACT_DIR/smoke.log" 2>&1
SMOKE_RC=$?
set -e
if ((SMOKE_RC != 0)); then
  echo "FAIL one-tick mock smoke exited $SMOKE_RC" >&2
  exit "$SMOKE_RC"
fi

# A separate short-lived mock process proves the loopback /health endpoint.
# Network namespace isolation remains none; the probe runs inside it.
HEALTH_NAME="crowdintel-health-$$"
cleanup_health() { docker rm -f "$HEALTH_NAME" >/dev/null 2>&1 || true; }
trap cleanup_health EXIT
docker run -d --name "$HEALTH_NAME" "${COMMON[@]}" -e BOT_TICKS=0 \
  -e BOT_METRICS_PORT=18080 "$IMAGE" >/dev/null
HEALTH_STATUS=000
for _ in $(seq 1 50); do
  HEALTH_STATUS="$(docker exec "$HEALTH_NAME" bash -c \
    'exec 3<>/dev/tcp/127.0.0.1/18080; printf "GET /health HTTP/1.0\r\nHost: localhost\r\n\r\n" >&3; IFS= read -r status <&3; printf "%s" "$status" | awk "{print \$2}"' 2>/dev/null || true)"
  if [[ "$HEALTH_STATUS" == "200" ]]; then break; fi
  sleep 0.1
done
docker logs "$HEALTH_NAME" >"$ARTIFACT_DIR/health.log" 2>&1
cleanup_health
trap cleanup EXIT
if [[ "$HEALTH_STATUS" != 200* ]]; then
  echo "FAIL /health did not return HTTP 200 (last status: $HEALTH_STATUS)" >&2
  exit 1
fi

python3 - "$ARTIFACT_DIR/smoke.json" "$USER_ID" "$SMOKE_RC" "$HEALTH_STATUS" <<'PY'
import json, sys
path, user, smoke_rc, health = sys.argv[1:]
data = {
    "schema": 1,
    "image": "crowdintel:ci",
    "user": user,
    "network": "none",
    "mode": "mock",
    "ticks": 1,
    "exit_code": int(smoke_rc),
    "health_status": int(health.split()[0]),
    "private_key_source": "ephemeral openssl rand -hex 32 generated at runtime",
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(data, handle, indent=2)
    handle.write("\n")
PY
unset KEY
cat "$ARTIFACT_DIR/smoke.json"
