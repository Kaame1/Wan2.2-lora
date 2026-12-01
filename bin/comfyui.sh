#!/usr/bin/env bash
# Start ComfyUI with the models from the Network Volume.
# Usage: bash bin/comfyui.sh [extra ComfyUI args]
# Open it from RunPod: Connect -> HTTP 8188. Stop with Ctrl+C.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

[[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed yet: run bin/setup.sh first"
mkdir -p "$COMFY_OUT"
cd "$COMFY_DIR"
exec "$COMFY_VENV/bin/python" main.py \
  --listen 0.0.0.0 --port "${COMFY_PORT:-8188}" \
  --models-directory "$MODELS_DIR" --output-directory "$COMFY_OUT" --disable-auto-launch \
  "$@"
