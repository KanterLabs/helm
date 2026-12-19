#!/usr/bin/env bash
# Review interaction journeys (P16, P17, J06, J09-J12, recovery) against a
# disposable local-auth server with the v2 workflow on.
# Failure inventory: test/e2e/REVIEW_UI_FAILURES.md.
#
#   test/e2e/review-ui.sh [playwright args]
#   HELM_REVIEW_UI_BINARY=/abs/helm test/e2e/review-ui.sh --grep J06
#
# Builds the web bundle into private scratch and serves it through a loopback
# proxy, so the embedded assets owned by run.sh are never rewritten.
set -Eeuo pipefail

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
artifact_dir=${HELM_E2E_ARTIFACT_DIR:-"$root/.artifacts/overhaul/review-ui-$(date -u +%Y%m%dT%H%M%SZ)"}
[[ ! -e "$artifact_dir" ]] || { printf 'Artifact directory already exists: %s\n' "$artifact_dir" >&2; exit 64; }
install -d -m 0755 "$artifact_dir"
work_dir=$(mktemp -d "${TMPDIR:-/tmp}/helm-review-ui.XXXXXX")
server_pid=
proxy_pid=

finish() {
  local status=$?
  trap - EXIT
  for pid in "$proxy_pid" "$server_pid"; do
    [[ -z "$pid" ]] || { kill -TERM "$pid" >/dev/null 2>&1 || true; wait "$pid" >/dev/null 2>&1 || true; }
  done
  # Name the attached screenshots and state captures so they can be read
  # without the report viewer. This runs before the credential gate scans.
  python3 - "$artifact_dir" <<'PY' || status=1
import base64, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
report = root / 'results.json'
if report.is_file():
    target = root / 'evidence'
    target.mkdir(exist_ok=True)
    def walk(suite):
        for spec in suite.get('specs', []):
            for test in spec['tests']:
                for result in test['results']:
                    for item in result.get('attachments', []):
                        if item.get('body') and pathlib.Path(item['name']).name == item['name']:
                            (target / item['name']).write_bytes(base64.b64decode(item['body']))
        for child in suite.get('suites', []):
            walk(child)
    for suite in json.loads(report.read_text())['suites']:
        walk(suite)
PY
  # Reporters have finished. Remove anything that carries a fixture credential.
  python3 "$root/test/e2e/evidence_credentials.py" "$artifact_dir" "$work_dir" || status=1
  (
    cd "$artifact_dir"
    printf 'command=test/e2e/review-ui.sh\nexit_status=%s\n' "$status" > evidence.metadata
    find . -type f ! -name SHA256SUMS -print0 | LC_ALL=C sort -z | xargs -0 sha256sum > SHA256SUMS
  ) || status=1
  rm -rf -- "$work_dir"
  printf 'Review UI evidence: %s\n' "$artifact_dir"
  exit "$status"
}
trap finish EXIT

binary=${HELM_REVIEW_UI_BINARY:-}
if [[ -z "$binary" ]]; then
  binary="$work_dir/helm"
  (cd "$root" && go build -o "$binary" ./cmd/helm)
fi
[[ -x "$binary" ]] || { printf 'Helm binary is not executable: %s\n' "$binary" >&2; exit 64; }
(cd "$root/web" && npx vite build --outDir "$work_dir/dist" --emptyOutDir >"$work_dir/web-build.private" 2>&1) || {
  tail -n 20 "$work_dir/web-build.private" >&2; exit 1;
}

read -r proxy_port server_port < <(python3 - <<'PY'
import socket
sockets = [socket.socket() for _ in range(2)]
for sock in sockets:
    sock.bind(('127.0.0.1', 0))
print(*(sock.getsockname()[1] for sock in sockets))
PY
)
origin="http://127.0.0.1:$proxy_port"
env -i PATH="$PATH" HOME="$HOME" TMPDIR="$work_dir" GOMAXPROCS=2 \
  HELM_ADDR="127.0.0.1:$server_port" HELM_DB="$work_dir/helm.db" HELM_AUTH_MODE=local \
  HELM_PUBLIC_ORIGIN="$origin" HELM_SECURE_COOKIES=false HELM_DEMO_SEED=false \
  HELM_AGENT_WORKFLOW_V2=true \
  "$binary" >"$work_dir/server.private" 2>&1 &
server_pid=$!
node "$root/test/e2e/review-ui-proxy.mjs" "$proxy_port" "$server_port" "$work_dir/dist" &
proxy_pid=$!

ready=false
for _ in $(seq 1 30); do
  kill -0 "$server_pid" >/dev/null 2>&1 || { printf 'Fixture server exited during startup\n' >&2; tail -n 5 "$work_dir/server.private" >&2; exit 1; }
  if curl --fail --silent --max-time 2 "$origin/readyz" >/dev/null; then ready=true; break; fi
  sleep 1
done
[[ "$ready" == true ]] || { printf 'Fixture did not become ready\n' >&2; exit 1; }

cd "$root/web"
HELM_E2E_BASE_URL="$origin" ROADMAP_E2E_BASE_URL="$origin" HELM_E2E_ARTIFACT_DIR="$artifact_dir" \
  HELM_E2E_DB="$work_dir/helm.db" HELM_E2E_REVIEW_REQUIRED=true \
  npx playwright test e2e/review-workflow.spec.ts "$@"
