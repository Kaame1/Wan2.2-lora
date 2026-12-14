#!/usr/bin/env bash
# Idempotent setup of the Wan 2.2 LoRA + video pipeline on a RunPod pod (/workspace).
# Installs everything and downloads ~102 GB of models (~10 min on a fast pod).
# Safe to re-run: finished steps are detected and skipped.
#
# Usage:
#   bash bin/setup.sh                  full setup (train + animate + inpaint + face), or a quick re-check
#   bash bin/setup.sh --stage STAGE    face (~3 GB) | photo (~30 GB) | video (~50 GB) | t2v (~67 GB) | full (~138 GB)
#   bash bin/setup.sh --face-only      alias for --stage face
#   bash bin/setup.sh --undress-only   alias for --stage photo
#   bash bin/setup.sh --animate-only   alias for --stage video
#   bash bin/setup.sh --no-models      software only, skip model downloads
#   bash bin/setup.sh --verify         also run deep checks (CUDA, ComfyUI node imports)
#   bash bin/setup.sh --only STEP      one step: system|uv|python|musubi|comfyui|facefusion|models|aux|verify
#
# Env: WORKSPACE (default /workspace), HF_TOKEN (optional, raises download limits).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '6,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

ONLY=""
DO_MODELS=1
DO_VERIFY=0
STAGE=full
while (($#)); do
  case "$1" in
    --no-models)    DO_MODELS=0 ;;
    --verify)       DO_VERIFY=1 ;;
    --face-only)    STAGE=face ;;
    --undress-only) STAGE=photo ;;
    --animate-only) STAGE=video ;;
    --stage)        STAGE="${2:-}"; shift ;;
    --only)         ONLY="${2:-}"; shift ;;
    -h|--help)   usage; exit 0 ;;
    *)           usage; die "unknown option: $1" ;;
  esac
  shift
done

# face  = FaceFusion only; photo = ComfyUI + SDXL inpaint; video = + Animate; full = everything.
case "$STAGE" in
  face)  WANT_MUSUBI=0; WANT_COMFY=0; WANT_FACE=1; WANT_MODELS=0; WANT_AUX=0; MODEL_FILTER="" ;;
  photo) WANT_MUSUBI=0; WANT_COMFY=1; WANT_FACE=0; WANT_MODELS=1; WANT_AUX=1; MODEL_FILTER="inpaint" ;;
  video) WANT_MUSUBI=0; WANT_COMFY=1; WANT_FACE=0; WANT_MODELS=1; WANT_AUX=1; MODEL_FILTER="inpaint,animate" ;;
  t2v)   WANT_MUSUBI=0; WANT_COMFY=1; WANT_FACE=0; WANT_MODELS=1; WANT_AUX=0; MODEL_FILTER="t2v" ;;
  full)  WANT_MUSUBI=1; WANT_COMFY=1; WANT_FACE=1; WANT_MODELS=1; WANT_AUX=1; MODEL_FILTER="" ;;
  *)     usage; die "unknown stage: $STAGE (face|photo|video|t2v|full)" ;;
esac

CONSTRAINTS="$STATE_DIR/torch-constraints.txt"
PIP_RAN=0

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
stamp_ok() { [[ -f "$1" && "$(cat "$1")" == "$2" ]]; }

# Shallow-fetch one exact commit or tag into $dir; no-op when already there.
git_sync() {
  local dir="$1" repo="$2" ref="$3"
  local pin="$dir/.git/pinned-ref"
  if [[ -f "$pin" && "$(cat "$pin")" == "$ref" ]] && git -C "$dir" rev-parse -q --verify HEAD >/dev/null; then
    return 0
  fi
  log "git: $(basename "$dir") @ $ref"
  if [[ ! -d "$dir/.git" ]]; then
    mkdir -p "$dir"
    git -C "$dir" init -q
    git -C "$dir" remote add origin "$repo"
  fi
  git -C "$dir" fetch -q --depth 1 origin "$ref"
  git -C "$dir" -c advice.detachedHead=false checkout -q --force FETCH_HEAD
  echo "$ref" > "$pin"
}

ensure_venv() {
  local venv="$1"
  if [[ ! -x "$venv/bin/python" ]] || ! "$venv/bin/python" -c 'import sys' >/dev/null 2>&1; then
    log "venv: $venv (python $PYTHON_VERSION)"
    uv venv --quiet --clear --python "$PYTHON_VERSION" "$venv"
  fi
}

# Pin torch to the CUDA 12.8 build so no later install can swap it for another build.
write_constraints() {
  local tag="${TORCH_INDEX_URL##*/}"
  mkdir -p "$STATE_DIR"
  printf 'torch==%s+%s\ntorchvision==%s+%s\ntorchaudio==%s+%s\n' \
    "$TORCH_VERSION" "$tag" "$TORCHVISION_VERSION" "$tag" "$TORCHAUDIO_VERSION" "$tag" > "$CONSTRAINTS"
}

install_torch() {
  local venv="$1" audio="${2:-}" tag="${TORCH_INDEX_URL##*/}" have
  have="$("$venv/bin/python" -c 'import importlib.metadata as m; print(m.version("torch"))' 2>/dev/null || true)"
  [[ "$have" == "$TORCH_VERSION+$tag" ]] && return 0
  log "torch $TORCH_VERSION+$tag -> $(basename "$venv") venv (~3 GB download)"
  local pkgs=("torch==$TORCH_VERSION" "torchvision==$TORCHVISION_VERSION")
  if [[ "$audio" == "--audio" ]]; then pkgs+=("torchaudio==$TORCHAUDIO_VERSION"); fi
  uv pip install --quiet --python "$venv/bin/python" --index-url "$TORCH_INDEX_URL" "${pkgs[@]}"
  PIP_RAN=1
}

comfy_args() { echo --models-directory "$MODELS_DIR" --disable-auto-launch; }

# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
step_preflight() {
  [[ "$(uname -m)" == "x86_64" ]] || die "only x86_64 pods are supported"
  if ! mountpoint -q "$WS"; then
    log "$WS is on the pod's own disk: it is deleted on Terminate, download LoRAs and results first"
  fi
  if command -v nvidia-smi >/dev/null 2>&1; then
    log "GPU: $(nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>/dev/null | head -1)"
  else
    log "GPU: none (CPU pod). Fine for installing and downloading."
  fi
  log "volume $WS: $(human "$(free_bytes "$WS")") free"
  if [[ -z "${TMUX:-}" && -t 1 ]]; then
    warn "not inside tmux: if SSH drops, setup stops. Safer: tmux new -s setup"
  fi
}

step_system() {
  local need=() c
  for c in git curl tmux ffmpeg rsync; do
    command -v "$c" >/dev/null 2>&1 || need+=("$c")
  done
  # Runtime libraries for OpenCV, used by the ComfyUI node packs.
  ldconfig -p 2>/dev/null | grep -q 'libGL\.so\.1' || need+=(libgl1)
  ldconfig -p 2>/dev/null | grep -q 'libglib-2\.0\.so\.0' || need+=(libglib2.0-0)
  if ((${#need[@]} == 0)); then
    ok "system packages"
    return
  fi
  local sudo=()
  if ((EUID != 0)); then
    if ! command -v sudo >/dev/null 2>&1; then
      warn "not root and no sudo: install manually: ${need[*]}"
      return
    fi
    sudo=(sudo)
  fi
  log "apt: installing ${need[*]}"
  "${sudo[@]}" env DEBIAN_FRONTEND=noninteractive apt-get update -qq
  "${sudo[@]}" env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ca-certificates "${need[@]}" >/dev/null
  ok "system packages installed"
}

step_uv() {
  local have=""
  [[ -x "$UV_INSTALL_DIR/uv" ]] && have="$("$UV_INSTALL_DIR/uv" --version | awk '{print $2}')"
  if [[ "$have" == "$UV_VERSION" ]]; then
    ok "uv $have"
    return
  fi
  log "uv $UV_VERSION -> $UV_INSTALL_DIR"
  local base="https://github.com/astral-sh/uv/releases/download/$UV_VERSION"
  local tgz="uv-x86_64-unknown-linux-gnu.tar.gz" tmp want got
  tmp="$(mktemp -d)"
  curl -fsSL -o "$tmp/$tgz" "$base/$tgz"
  curl -fsSL -o "$tmp/$tgz.sha256" "$base/$tgz.sha256"
  want="$(awk '{print $1}' "$tmp/$tgz.sha256")"
  got="$(sha256sum "$tmp/$tgz" | awk '{print $1}')"
  [[ -n "$want" && "$want" == "$got" ]] || die "uv download checksum mismatch"
  mkdir -p "$UV_INSTALL_DIR"
  tar -xzf "$tmp/$tgz" -C "$UV_INSTALL_DIR" --strip-components=1
  rm -rf "$tmp"
  ok "uv $("$UV_INSTALL_DIR/uv" --version | awk '{print $2}')"
}

step_python() {
  uv python install --quiet "$PYTHON_VERSION"
  ok "python $(uv python find "$PYTHON_VERSION")"
}

step_musubi() {
  git_sync "$MUSUBI_DIR" "$MUSUBI_REPO" "$MUSUBI_REF"
  ensure_venv "$MUSUBI_VENV"
  install_torch "$MUSUBI_VENV"
  local stamp="$MUSUBI_VENV/.pipeline-stamp"
  local want="musubi=$MUSUBI_REF torch=$TORCH_VERSION"
  if stamp_ok "$stamp" "$want"; then
    ok "musubi-tuner ${MUSUBI_REF:0:10}"
    return
  fi
  log "musubi-tuner: installing dependencies"
  uv pip install --quiet --python "$MUSUBI_VENV/bin/python" --constraint "$CONSTRAINTS" -e "$MUSUBI_DIR"
  PIP_RAN=1
  echo "$want" > "$stamp"
  ok "musubi-tuner installed"
}

step_comfyui() {
  git_sync "$COMFY_DIR" "$COMFY_REPO" "$COMFY_REF"
  local reqs=(-r "$COMFY_DIR/requirements.txt")
  local want="comfy=$COMFY_REF torch=$TORCH_VERSION"
  local entry name url ref
  for entry in "${COMFY_NODES[@]}"; do
    IFS='|' read -r name url ref <<< "$entry"
    git_sync "$COMFY_DIR/custom_nodes/$name" "$url" "$ref"
    if [[ -f "$COMFY_DIR/custom_nodes/$name/requirements.txt" ]]; then
      reqs+=(-r "$COMFY_DIR/custom_nodes/$name/requirements.txt")
    fi
    want+=" $name=$ref"
  done
  ensure_venv "$COMFY_VENV"
  install_torch "$COMFY_VENV" --audio
  local stamp="$COMFY_VENV/.pipeline-stamp"
  if stamp_ok "$stamp" "$want"; then
    ok "ComfyUI $COMFY_REF + ${#COMFY_NODES[@]} node packs"
    return
  fi
  log "ComfyUI: installing dependencies"
  uv pip install --quiet --python "$COMFY_VENV/bin/python" --constraint "$CONSTRAINTS" "${reqs[@]}"
  PIP_RAN=1
  echo "$want" > "$stamp"
  ok "ComfyUI installed"
}

step_facefusion() {
  git_sync "$FACE_FUSION_DIR" "$FACE_FUSION_REPO" "$FACE_FUSION_REF"
  ensure_venv "$FACE_FUSION_VENV"
  local stamp="$FACE_FUSION_VENV/.pipeline-stamp"
  local want="facefusion=$FACE_FUSION_REF ort=$ONNXRUNTIME_GPU_VERSION cuda-libs=1"
  if stamp_ok "$stamp" "$want"; then
    ok "FaceFusion ${FACE_FUSION_REF}"
  else
    log "FaceFusion: installing dependencies"
    uv pip install --quiet --python "$FACE_FUSION_VENV/bin/python" -r "$FACE_FUSION_DIR/requirements.txt"
    # requirements.txt pulls the CPU onnxruntime; replace it with the CUDA build (same module name).
    uv pip uninstall --quiet --python "$FACE_FUSION_VENV/bin/python" onnxruntime onnxruntime-gpu onnxruntime-openvino \
      >/dev/null 2>&1 || true
    uv pip install --quiet --python "$FACE_FUSION_VENV/bin/python" "onnxruntime-gpu==$ONNXRUNTIME_GPU_VERSION"
    # onnxruntime-gpu does not bundle CUDA/cuDNN; the PyTorch image may not expose them on
    # LD_LIBRARY_PATH, so install the matching CUDA 12 / cuDNN 9 wheels into the venv.
    log "FaceFusion: installing CUDA 12 / cuDNN 9 libraries"
    uv pip install --quiet --python "$FACE_FUSION_VENV/bin/python" \
      nvidia-cublas-cu12 nvidia-cudnn-cu12 nvidia-cufft-cu12 nvidia-curand-cu12 nvidia-cuda-runtime-cu12
    PIP_RAN=1
    echo "$want" > "$stamp"
    ok "FaceFusion installed"
  fi
  # Default models (~2 GB) go into the repo dir on the pod disk; anything else is fetched on first use.
  if ((DO_MODELS)); then
    if [[ ! -d "$FACE_FUSION_DIR/.assets/models" ]] || [[ -z "$(ls -A "$FACE_FUSION_DIR/.assets/models" 2>/dev/null)" ]]; then
      log "FaceFusion: downloading default models (~2 GB)"
      ( cd "$FACE_FUSION_DIR" && "$FACE_FUSION_VENV/bin/python" facefusion.py force-download --log-level warn ) \
        || warn "FaceFusion model download failed; it will retry on the first face_swap.sh run"
    fi
    ok "FaceFusion models"
    local yunet="$MODELS_DIR/detection/face_detection_yunet_2023mar.onnx"
    if [[ ! -f "$yunet" ]]; then
      log "FaceFusion: YuNet face detector (~230 KB)"
      mkdir -p "$(dirname "$yunet")"
      curl -fsSL -o "$yunet" \
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx"
    fi
    ok "YuNet face detector"
  fi
}

step_aux() {
  # Small HF repos used by bin/clothes_mask.py and bin/describe.py (photo undress helpers).
  local seg="$MODELS_DIR/hf/segformer_clothes" qwen="$MODELS_DIR/hf/qwen25vl3b"
  if ((DO_MODELS)); then
    if [[ ! -f "$seg/config.json" || ! -f "$seg/model.safetensors" ]]; then
      log "aux: segformer clothes (~110 MB)"
      mkdir -p "$seg"
      hf_cli download "$AUX_SEGFORMER_REPO" config.json preprocessor_config.json model.safetensors \
        --local-dir "$seg" >/dev/null
    fi
    if [[ ! -f "$qwen/config.json" || ! -f "$qwen/model.safetensors.index.json" ]]; then
      log "aux: Qwen2.5-VL-3B (~7 GB)"
      mkdir -p "$qwen"
      hf_cli download "$AUX_QWEN_REPO" --local-dir "$qwen" >/dev/null
    fi
  fi
  if [[ -x "$COMFY_VENV/bin/python" ]]; then
    uv pip install --quiet --python "$COMFY_VENV/bin/python" --constraint "$CONSTRAINTS" timm einops sentencepiece qwen-vl-utils
  fi
  ok "aux models (segformer, qwen2.5-vl)"
}

MISSING=()
MISSING_BYTES=0
TOTAL_BYTES=0
plan_model() {
  local dest="$1" size="$4"
  TOTAL_BYTES=$((TOTAL_BYTES + size))
  if [[ "$(file_size "$MODELS_DIR/$dest")" != "$size" ]]; then
    MISSING+=("$dest")
    MISSING_BYTES=$((MISSING_BYTES + size))
  fi
}

fetch_model() {
  local dest="$1" repo="$2" path="$3" size="$4"
  local target="$MODELS_DIR/$dest"
  local stage="$STAGE_DIR/${repo//\//__}"
  [[ "$(file_size "$target")" == "$size" ]] && return 0
  log "download $(human "$size")  $dest"
  mkdir -p "$stage" "$(dirname "$target")"
  local try
  for try in 1 2 3; do
    if hf_cli download "$repo" "$path" --local-dir "$stage" >/dev/null; then
      break
    fi
    ((try < 3)) || die "giving up on $dest"
    warn "download failed (try $try/3), retrying: $repo/$path"
    sleep 10
  done
  local got
  got="$(file_size "$stage/$path")"
  if [[ "$got" != "$size" ]]; then
    die "size mismatch for $dest: got $got, expected $size (upstream changed? update config/models.tsv)"
  fi
  mv -f "$stage/$path" "$target"
  ok "$dest"
}

step_models() {
  MISSING=(); MISSING_BYTES=0; TOTAL_BYTES=0
  for_each_model plan_model
  if ((${#MISSING[@]} == 0)); then
    ok "models: all $(human "$TOTAL_BYTES") present"
    return
  fi
  local free headroom=$((3 * 1024 * 1024 * 1024))
  free="$(free_bytes "$WS")"
  log "models: ${#MISSING[@]} to download, $(human "$MISSING_BYTES") (free: $(human "$free"))"
  if ((free < MISSING_BYTES + headroom)); then
    die "not enough space on $WS: need $(human $((MISSING_BYTES + headroom))), have $(human "$free"). Increase the volume size in RunPod -> Storage."
  fi
  if [[ -z "${HF_TOKEN:-}" ]]; then
    log "HF_TOKEN not set: fine for these public models (a token only raises rate limits)"
  fi
  for_each_model fetch_model
  rm -rf "$STAGE_DIR"
  ok "models: all $(human "$TOTAL_BYTES") present"
}

step_verify() {
  local v out nv_libs venvs=()
  if ((WANT_MUSUBI)); then venvs+=("$MUSUBI_VENV"); fi
  if ((WANT_COMFY)); then venvs+=("$COMFY_VENV"); fi
  if ((${#venvs[@]})); then
    log "verify: torch + CUDA"
    for v in "${venvs[@]}"; do
      if [[ ! -x "$v/bin/python" ]]; then
        warn "missing venv $v"
        continue
      fi
      "$v/bin/python" - "$(basename "$v")" <<'PY' || warn "torch check failed in $v"
import sys, torch
cuda = torch.cuda.is_available()
gpu = torch.cuda.get_device_name(0) if cuda else "no GPU visible"
print(f"  {sys.argv[1]:8s} torch {torch.__version__}, CUDA: {cuda} ({gpu})")
PY
    done
  fi
  if ((WANT_MUSUBI)); then
    "$MUSUBI_VENV/bin/python" -c 'import musubi_tuner, accelerate, transformers' \
      && ok "musubi-tuner imports" || warn "musubi-tuner import failed"
  fi

  if ((WANT_FACE)); then
    log "verify: onnxruntime CUDA (FaceFusion)"
    nv_libs="$(find "$FACE_FUSION_VENV" -type d -path '*/site-packages/nvidia/*/lib' 2>/dev/null | paste -sd: -)"
    if [[ -d /usr/local/cuda/lib64 ]]; then nv_libs="/usr/local/cuda/lib64${nv_libs:+:$nv_libs}"; fi
    LD_LIBRARY_PATH="$nv_libs${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" "$FACE_FUSION_VENV/bin/python" - <<'PY' \
      || warn "onnxruntime CUDA provider missing (FaceFusion would run on CPU)"
import onnxruntime as ort
providers = ort.get_available_providers()
print("  providers:", ", ".join(providers))
raise SystemExit(0 if "CUDAExecutionProvider" in providers else 1)
PY
  fi

  if ((WANT_COMFY)); then
    log "verify: ComfyUI loads its node packs (~1 min)"
    # shellcheck disable=SC2046
    out="$(cd "$COMFY_DIR" && "$COMFY_VENV/bin/python" main.py --quick-test-for-ci --cpu $(comfy_args) 2>&1)" \
      || warn "ComfyUI quick test exited with an error"
    if grep -q 'IMPORT FAILED' <<< "$out"; then
      grep 'IMPORT FAILED' <<< "$out" | sed 's/^/  /'
      warn "some ComfyUI node packs failed to import (full log: $LOG_FILE)"
      printf '%s\n' "$out" >> "$LOG_FILE"
    else
      ok "ComfyUI + node packs import"
    fi

    if ((DO_MODELS)); then
      MISSING=(); MISSING_BYTES=0; TOTAL_BYTES=0
      for_each_model plan_model
      if ((${#MISSING[@]})); then
        warn "missing models: ${MISSING[*]}"
      else
        ok "models: all present"
      fi
    fi
  fi
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
[[ -d "$WS" ]] || die "$WS does not exist. Deploy the pod with the Network Volume attached, or set WORKSPACE."
mkdir -p "$MODELS_DIR" "$VENVS_DIR" "$JOBS_DIR" "$LOG_DIR" "$STATE_DIR"
take_lock setup "setup.sh"
LOG_FILE="$LOG_DIR/setup-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$LOG_FILE") 2>&1

step_preflight

if [[ -n "$ONLY" ]]; then
  case "$ONLY" in
    system|uv|python|musubi|comfyui|facefusion|models|aux|verify) ;;
    *) die "unknown step: $ONLY (system|uv|python|musubi|comfyui|facefusion|models|aux|verify)" ;;
  esac
  if [[ "$ONLY" != system && "$ONLY" != uv ]] && ! command -v uv >/dev/null 2>&1; then
    die "uv is not installed yet: run the full bin/setup.sh first"
  fi
  write_constraints
  "step_$ONLY"
  exit 0
fi

FIRST_RUN=1
[[ -f "$STATE_DIR/setup.ok" ]] && FIRST_RUN=0

step_system
step_uv
step_python
if ((WANT_MUSUBI || WANT_COMFY)); then write_constraints; fi
if ((WANT_MUSUBI)); then step_musubi; fi
if ((WANT_COMFY)); then step_comfyui; fi
if ((WANT_FACE)); then step_facefusion; fi
if ((WANT_MODELS && DO_MODELS)); then
  step_models
elif ((WANT_MODELS)); then
  log "models: skipped (--no-models)"
fi
if ((WANT_AUX)); then
  step_aux
fi
if ((DO_VERIFY || FIRST_RUN || PIP_RAN)); then
  step_verify
fi

# The package cache lives on the container disk and is useless after install.
if ((PIP_RAN)); then
  uv cache clean --quiet || true
fi

{
  echo "date=$(date -Is)"
  echo "stage=$STAGE"
  echo "musubi=$MUSUBI_REF comfy=$COMFY_REF facefusion=$FACE_FUSION_REF torch=$TORCH_VERSION uv=$UV_VERSION"
} > "$STATE_DIR/setup.ok"

log "done in $((SECONDS / 60))m $((SECONDS % 60))s (stage $STAGE). Volume: $(human "$(free_bytes "$WS")") free. Log: $LOG_FILE"
case "$STAGE" in
  face)  log "next: bash $REPO_DIR/bin/face_swap.sh JOB --source a.jpg b.jpg c.jpg --hq" ;;
  photo) log "next: bash $REPO_DIR/bin/undress.sh JOB --prep   (then paint the mask and run undress.sh JOB)" ;;
  video) log "next: bash $REPO_DIR/bin/undress.sh JOB --prep, then make_video.sh JOB --point X,Y --ref undressed.png" ;;
  full)  log "start ComfyUI: bash $REPO_DIR/bin/comfyui.sh   (RunPod: Connect -> HTTP 8188)" ;;
esac
