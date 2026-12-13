#!/usr/bin/env bash
# Start the media job web panel (foreground; run it inside tmux).
#   WEB_PORT  - port (default 8000)
#   WEB_TOKEN - access token; empty = no login
set -euo pipefail
WS="${WORKSPACE:-/workspace}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$WS/.local/bin:$PATH"
VENV="$WS/venvs/web"
PORT="${WEB_PORT:-8000}"

deps_ok() {
  "$VENV/bin/python" - <<'PY' 2>/dev/null
import importlib.util as u
import fastapi, uvicorn  # noqa: F401
assert u.find_spec("python_multipart") or u.find_spec("multipart")
PY
}

if [[ ! -x "$VENV/bin/python" ]] || ! deps_ok; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "[webapp] uv not found (expected at $WS/.local/bin/uv)" >&2
    exit 1
  fi
  echo "[webapp] creating venv $VENV ..."
  [[ -x "$VENV/bin/python" ]] || uv venv --quiet --python 3.12 "$VENV"
  uv pip install --quiet --python "$VENV/bin/python" fastapi uvicorn python-multipart
fi

cd "$REPO"
echo "[webapp] listening on http://0.0.0.0:${PORT}  (repo: $REPO, jobs: $WS/jobs/video)"
echo "[webapp] RunPod: expose HTTP port ${PORT} in the pod settings (Edit Pod -> Expose HTTP Ports),"
if [[ -n "${RUNPOD_POD_ID:-}" ]]; then
  echo "[webapp]         then open https://${RUNPOD_POD_ID}-${PORT}.proxy.runpod.net/"
else
  echo "[webapp]         then open the proxy URL: https://<POD_ID>-${PORT}.proxy.runpod.net/"
fi
if [[ -z "${WEB_TOKEN:-}" ]]; then
  echo "[webapp] WARNING: WEB_TOKEN is empty - anyone with the URL can use the panel."
fi
exec env WORKSPACE="$WS" "$VENV/bin/python" -m uvicorn webapp:app --app-dir bin \
  --host 0.0.0.0 --port "$PORT" --timeout-graceful-shutdown 5
