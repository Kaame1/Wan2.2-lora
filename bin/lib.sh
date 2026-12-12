# Shared paths, environment and helpers for all pipeline scripts.
# Usage (from another script in bin/):  source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
# shellcheck shell=bash
# shellcheck disable=SC2034  # variables are used by the scripts that source this file

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../config/versions.sh
source "$REPO_DIR/config/versions.sh"
MODELS_MANIFEST="$REPO_DIR/config/models.tsv"

# --- Layout under /workspace (pod disk or Network Volume) --------------------
WS="${WORKSPACE:-/workspace}"
MODELS_DIR="$WS/models"
VENVS_DIR="$WS/venvs"
MUSUBI_DIR="$WS/musubi-tuner"
COMFY_DIR="$WS/ComfyUI"
JOBS_DIR="$WS/jobs"
LOG_DIR="$WS/logs"
STATE_DIR="$WS/.state"
STAGE_DIR="$WS/.cache/hf-stage"      # partial downloads survive a pod restart
MUSUBI_VENV="$VENVS_DIR/musubi"
COMFY_VENV="$VENVS_DIR/comfyui"
FACE_FUSION_DIR="$WS/facefusion"
FACE_FUSION_VENV="$VENVS_DIR/facefusion"
COMFY_OUT="$WS/jobs/.comfy-output"   # ComfyUI output dir; bin/comfy.py moves results out of it

# Container-disk cache (wiped on Terminate, never eats volume space).
LOCAL_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}"

# --- uv: the binary and the managed Python live under /workspace -------------
export UV_INSTALL_DIR="$WS/.local/bin"
export UV_PYTHON_INSTALL_DIR="$WS/.python"
export UV_PYTHON_PREFERENCE=only-managed
export UV_CACHE_DIR="${UV_CACHE_DIR:-$LOCAL_CACHE/uv}"
export UV_LINK_MODE=copy             # cache and venvs are on different filesystems
export PATH="$UV_INSTALL_DIR:$PATH"

# --- Hugging Face: fast xet transfers, no extra disk cache --------------------
export HF_HOME="${HF_HOME:-$LOCAL_CACHE/huggingface}"
export HF_XET_HIGH_PERFORMANCE=1
export HF_XET_CHUNK_CACHE_SIZE_BYTES=0
export HF_HUB_DISABLE_TELEMETRY=1

# --- Helpers ----------------------------------------------------------------
log()  { printf '\033[1;36m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
ok()   { printf '\033[1;32m[%s] ok:\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
warn() { printf '\033[1;33m[%s] WARN:\033[0m %s\n' "$(date +%H:%M:%S)" "$*" >&2; }
die()  { printf '\033[1;31m[%s] ERROR:\033[0m %s\n' "$(date +%H:%M:%S)" "$*" >&2; exit 1; }

human()      { numfmt --to=si --suffix=B "$1"; }
free_bytes() { df --output=avail -B1 "$1" | tail -1 | tr -d ' '; }
file_size()  { stat -c %s "$1" 2>/dev/null || echo 0; }

# One-at-a-time guard (flock). Child processes of the lock holder skip it via the env flag.
take_lock() {
  local name="$1" what="$2" flag="PIPELINE_LOCK_${1^^}"
  [[ -n "${!flag:-}" ]] && return 0
  mkdir -p "$STATE_DIR"
  exec 9>"$STATE_DIR/$name.lock"
  flock -n 9 || die "$what is already running in another terminal. Check it: tmux attach -t work"
  export "$flag=1"
}

# Run the Hugging Face CLI from a throwaway uv tool env (no venv needed).
hf_cli() { uvx --quiet --python "$PYTHON_VERSION" --from "huggingface_hub==$HF_HUB_VERSION" hf "$@"; }

# Iterate over config/models.tsv; calls "$1 dest repo path size used_by" per entry.
# MODEL_FILTER (comma list, e.g. "inpaint,animate") keeps only rows whose used_by overlaps it.
for_each_model() {
  local fn="$1" dest repo path size used_by tag match
  while IFS=$'\t' read -r dest repo path size used_by; do
    [[ -z "$dest" || "$dest" == \#* ]] && continue
    if [[ -n "${MODEL_FILTER:-}" ]]; then
      match=0
      for tag in ${used_by//,/ }; do
        [[ ",$MODEL_FILTER," == *",$tag,"* ]] && match=1
      done
      ((match)) || continue
    fi
    "$fn" "$dest" "$repo" "$path" "$size" "$used_by"
  done < "$MODELS_MANIFEST"
}
