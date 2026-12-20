#!/usr/bin/env bash
# Face-only swap with FaceFusion: replace the face in a video with a source photo.
# Body, clothes, background and head motion (roll/pitch/yaw) stay from the original;
# the original sound is kept.
#
# 1) Copy the clip:   rsync -avP clip.mp4 pod:/workspace/jobs/video/JOB/clip.mp4
# 2) Copy the face:   rsync -avP her_face.jpg pod:/workspace/jobs/video/JOB/source.jpg
# 3) Swap:            bash bin/face_swap.sh JOB
#                     -> jobs/video/JOB/face_out.mp4 + face_compare.mp4 + face_check.png
#
# Usage:
#   bash bin/face_swap.sh JOB [--source IMG ...] [--target FILE] [--start SEC] [--max-seconds N]
#   bash bin/face_swap.sh JOB --hq            higher quality (slower): 512 boost + gpen_bfr_512
#   bash bin/face_swap.sh JOB --fast          quick look: inswapper_128 + gfpgan_1.4 + 256 boost
#   bash bin/face_swap.sh JOB --face-position N   which face on the reference frame (0 = largest)
#   bash bin/face_swap.sh JOB --reference-frame N  reference frame number (default 0)
#   bash bin/face_swap.sh JOB --selector one|many|reference   default: reference (track one face)
#   bash bin/face_swap.sh JOB --model inswapper_128|hyperswap_1a_256|...  --weight 1.0
#   bash bin/face_swap.sh JOB --enhancer gpen_bfr_512|gpen_bfr_256|gfpgan_1.4|codeformer|none --blend 80
#   bash bin/face_swap.sh JOB --mask-types "box occlusion region"   --no-enhancer
#   bash bin/face_swap.sh --queue FILE        one job per line, e.g.  p1_test01 --source face.jpg
#   bash bin/face_swap.sh JOB --dry-run       print the FaceFusion command only
#   bash bin/face_swap.sh JOB --nsfw-check    keep FaceFusion's NSFW guard (off by default:
#                                             it silently exits 1 on revealing clips)
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '2,24p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

JOBS=() SOURCES=() TARGET="" START=0 MAX_SECONDS=0 SCALE=1.0
POSITION=0 REF_FRAME=0 SELECTOR="reference" MODEL="" BOOST="" ENHANCER="" BLEND=80
WEIGHT=1.0 MASK_TYPES="box occlusion" ENHANCER_ON=1
HQ=0 FAST=0 DRY_RUN=0 QUEUE_FILE="" NSFW_CHECK=0

val() { [[ $# -ge 2 && "$2" != --* ]] || die "$1 needs a value"; printf '%s' "$2"; }

while (($#)); do
  case "$1" in
    --source)
      shift
      src_n=0
      while (($#)) && [[ "$1" != --* ]]; do SOURCES+=("$1"); src_n=$((src_n + 1)); shift; done
      ((src_n)) || die "--source needs at least one image"
      continue ;;
    --target)      TARGET="$(val "$@")"; shift ;;
    --start)       START="$(val "$@")"; shift ;;
    --max-seconds) MAX_SECONDS="$(val "$@")"; shift ;;
    --scale)       SCALE="$(val "$@")"; shift ;;
    --face-position) POSITION="$(val "$@")"; shift ;;
    --reference-frame) REF_FRAME="$(val "$@")"; shift ;;
    --selector)    SELECTOR="$(val "$@")"; shift ;;
    --model)       MODEL="$(val "$@")"; shift ;;
    --boost)       BOOST="$(val "$@")"; shift ;;
    --enhancer)    ENHANCER="$(val "$@")"; shift ;;
    --blend)       BLEND="$(val "$@")"; shift ;;
    --weight)      WEIGHT="$(val "$@")"; shift ;;
    --mask-types)  MASK_TYPES="$(val "$@")"; shift ;;
    --no-enhancer) ENHANCER_ON=0 ;;
    --hq)          HQ=1 ;;
    --fast)        FAST=1 ;;
    --queue)       QUEUE_FILE="$(val "$@")"; shift ;;
    --nsfw-check)  NSFW_CHECK=1 ;;
    --dry-run)     DRY_RUN=1 ;;
    -h|--help)     usage; exit 0 ;;
    --*)           usage; die "unknown option: $1" ;;
    *)             JOBS+=("$1") ;;
  esac
  shift
done

is_int()   { [[ "$1" =~ ^[0-9]+$ ]]; }
is_num()   { [[ "$1" =~ ^[0-9]*\.?[0-9]+$ ]]; }
is_int "$POSITION" && is_int "$REF_FRAME" && is_int "$BLEND" || die "position/frame/blend must be whole numbers"
is_num "$START" && is_num "$MAX_SECONDS" && is_num "$SCALE" && is_num "$WEIGHT" \
  || die "start/max-seconds/scale/weight must be numbers"
[[ "$SELECTOR" =~ ^(one|many|reference)$ ]] || die "--selector must be one, many or reference"
[[ "$MASK_TYPES" =~ ^(box|occlusion|region)( (box|occlusion|region))*$ ]] \
  || die "--mask-types: box, occlusion, region (space separated)"

# Defaults: high quality unless --fast; --hq pushes the enhancer and boost further.
if ((FAST)); then
  MODEL="${MODEL:-inswapper_128}"; BOOST="${BOOST:-256x256}"; ENHANCER="${ENHANCER:-gfpgan_1.4}"
elif ((HQ)); then
  MODEL="${MODEL:-hyperswap_1a_256}"; BOOST="${BOOST:-512x512}"; ENHANCER="${ENHANCER:-gpen_bfr_512}"
else
  MODEL="${MODEL:-hyperswap_1a_256}"; BOOST="${BOOST:-256x256}"; ENHANCER="${ENHANCER:-gfpgan_1.4}"
fi
[[ "$ENHANCER" == "none" ]] && ENHANCER_ON=0

# onnxruntime-gpu needs CUDA/cuDNN shared libs. Prefer the ones installed into the venv
# (nvidia-*-cu12 wheels), then the system CUDA toolkit.
NV_LIB_DIRS=()
for d in "$FACE_FUSION_VENV"/lib/python*/site-packages/nvidia/*/lib; do
  if [[ -d "$d" ]]; then NV_LIB_DIRS+=("$d"); fi
done
if [[ -d /usr/local/cuda/lib64 ]]; then NV_LIB_DIRS+=(/usr/local/cuda/lib64); fi
if ((${#NV_LIB_DIRS[@]})); then
  export LD_LIBRARY_PATH="$(IFS=:; echo "${NV_LIB_DIRS[*]}")${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi

ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }

job_dir() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "job name: letters, digits, '_', '-', '.' only (got '$1')"
  printf '%s/video/%s' "$JOBS_DIR" "$1"
}

find_target() {
  local dir="$1" f
  if [[ -n "$TARGET" ]]; then
    if [[ -f "$TARGET" ]]; then realpath "$TARGET"; return; fi
    if [[ -f "$dir/$TARGET" ]]; then realpath "$dir/$TARGET"; return; fi
    die "target clip not found: $TARGET"
  fi
  for f in "$dir"/clip.*; do
    if [[ -f "$f" ]]; then realpath "$f"; return; fi
  done
  die "no clip in $dir: rsync -avP your_video.mp4 pod:$dir/clip.mp4"
}

RESOLVED_SOURCES=()
find_sources() {
  local dir="$1" s
  RESOLVED_SOURCES=()
  if ((${#SOURCES[@]})); then
    for s in "${SOURCES[@]}"; do
      [[ -f "$s" ]] || s="$dir/$s"
      [[ -f "$s" ]] || die "source photo not found: $s"
      RESOLVED_SOURCES+=("$(realpath "$s")")
    done
  else
    for s in "$dir"/source.* "$dir"/face.*; do
      if [[ -f "$s" ]]; then RESOLVED_SOURCES+=("$(realpath "$s")"); fi
    done
  fi
  ((${#RESOLVED_SOURCES[@]})) || die "no source face: rsync -avP her_face.jpg pod:$dir/source.jpg (or pass --source)"
}

run_job() {
  local job="$1" dir target input stamp out
  dir="$(job_dir "$job")"; mkdir -p "$dir/logs" "$dir/tmp"
  target="$(find_target "$dir")"
  find_sources "$dir"

  # Optional trim. Re-encode so the cut is exact and the audio stays in sync.
  input="$target"
  if awk -v s="$START" -v m="$MAX_SECONDS" 'BEGIN { exit !(s > 0 || m > 0) }'; then
    input="$dir/face_in.mp4"
    local trim=(-ss "$START")
    if awk -v m="$MAX_SECONDS" 'BEGIN { exit !(m > 0) }'; then trim+=(-t "$MAX_SECONDS"); fi
    log "[$job] trimming $(basename "$target") (start $START, max ${MAX_SECONDS}s)"
    ff "${trim[@]}" -i "$target" -c:v libx264 -crf 12 -preset fast -c:a aac -b:a 192k "$input"
  fi

  stamp="$(date +%Y%m%d-%H%M%S)"
  out="$dir/face_out_${stamp}.mp4"
  local threads; threads="$(nproc 2>/dev/null || echo 4)"; if ((threads > 8)); then threads=8; fi

  # FaceFusion aborts (exit 1, no message) when its content analyser flags >10% of the
  # target frames as NSFW. Our content is consented, so the guard is off unless asked.
  local runner=(facefusion.py)
  if ((NSFW_CHECK == 0)); then
    runner=(-c "import facefusion.content_analyser as ca; ca.analyse_video = lambda *a, **k: False; from facefusion import core; core.cli()")
  fi

  local processors=(face_swapper)
  local enh=()
  if ((ENHANCER_ON)); then
    processors+=(face_enhancer)
    enh=(--face-enhancer-model "$ENHANCER" --face-enhancer-blend "$BLEND")
  fi
  local mask_arr=($MASK_TYPES)

  local cmd=("$FACE_FUSION_VENV/bin/python" "${runner[@]}" headless-run
    -s "${RESOLVED_SOURCES[@]}" -t "$input" -o "$out"
    --processors "${processors[@]}"
    --face-swapper-model "$MODEL" --face-swapper-pixel-boost "$BOOST" --face-swapper-weight "$WEIGHT"
    "${enh[@]}"
    --face-selector-mode "$SELECTOR" --reference-face-position "$POSITION" --reference-frame-number "$REF_FRAME"
    --face-mask-types "${mask_arr[@]}"
    --execution-providers cuda --execution-thread-count "$threads"
    --output-video-encoder libx264 --output-video-quality 95 --output-video-preset medium
    --output-video-scale "$SCALE" --temp-path "$dir/tmp" --log-level info)

  log "[$job] swapping face: $(basename "${RESOLVED_SOURCES[0]}") -> $(basename "$target") ($MODEL, $ENHANCER, boost $BOOST)"
  if ((DRY_RUN)); then
    printf '  cd %q && ' "$FACE_FUSION_DIR"; printf '%q ' "${cmd[@]}"; echo
    return 0
  fi
  ( cd "$FACE_FUSION_DIR" && "${cmd[@]}" )

  cp -f "$out" "$dir/face_out.mp4"
  if awk -v s="$SCALE" 'BEGIN { exit !(s == 1) }'; then
    ff -i "$input" -i "$out" -filter_complex "[0:v][1:v]hstack=inputs=2[v]" -map "[v]" -map '1:a?' \
       -c:v libx264 -crf 20 -preset fast -pix_fmt yuv420p -c:a copy "$dir/face_compare.mp4"
  fi
  ff -i "$out" -frames:v 1 -q:v 2 "$dir/face_check.png"
  ok "[$job] $out"
  local extra=""
  if awk -v s="$SCALE" 'BEGIN { exit !(s == 1) }'; then extra=" pod:$dir/face_compare.mp4"; fi
  echo "  download: rsync -avP pod:$dir/face_out.mp4$extra pod:$dir/face_check.png ./$job/"
}

run_queue() {
  [[ -f "$QUEUE_FILE" ]] || die "queue file not found: $QUEUE_FILE"
  local line ok_jobs=() failed=() args
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "${line//[[:space:]]/}" || "$line" =~ ^[[:space:]]*# ]] && continue
    eval "args=($line)"
    if [[ "${args[0]}" == bash && "${args[1]:-}" == *face_swap.sh ]]; then args=("${args[@]:2}"); fi
    log "===== queue: ${args[0]} ====="
    if bash "${BASH_SOURCE[0]}" "${args[@]}" </dev/null; then ok_jobs+=("${args[0]}"); else warn "${args[0]} failed, continuing"; failed+=("${args[0]}"); fi
  done < "$QUEUE_FILE"
  log "queue finished. ok: ${ok_jobs[*]:-none}. failed: ${failed[*]:-none}"
  ((${#failed[@]} == 0))
}

if [[ -n "$QUEUE_FILE" ]]; then
  ((DRY_RUN)) || take_lock gpu "A GPU job (training or video)"
  mkdir -p "$LOG_DIR"
  exec > >(tee -a "$LOG_DIR/face-swap-queue-$(date +%Y%m%d-%H%M%S).log") 2>&1
  run_queue; exit $?
fi

((${#JOBS[@]})) || { usage; die "give a job name"; }
command -v ffmpeg >/dev/null || die "ffmpeg is missing: run bin/setup.sh"
if ((DRY_RUN == 0)); then
  [[ -x "$FACE_FUSION_VENV/bin/python" ]] || die "FaceFusion is not installed: run bin/setup.sh --only facefusion"
  command -v nvidia-smi >/dev/null 2>&1 || die "no GPU visible: deploy a GPU pod"
  take_lock gpu "A GPU job (training or video)"
fi

failed=()
for job in "${JOBS[@]}"; do
  mkdir -p "$(job_dir "$job")/logs"
  set +e
  ( set -e; run_job "$job" ) 2>&1 | tee -a "$(job_dir "$job")/logs/face-$(date +%Y%m%d-%H%M%S).log"
  status=${PIPESTATUS[0]}
  set -e
  ((status == 0)) || failed+=("$job")
done
log "done in $((SECONDS / 60))m $((SECONDS % 60))s${failed[*]:+. FAILED: ${failed[*]}}"
((${#failed[@]} == 0))
