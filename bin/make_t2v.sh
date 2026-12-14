#!/usr/bin/env bash
# Text-to-video with Wan 2.2 T2V (one ~5 s chunk, no audio).
#
# Usage:
#   bash bin/make_t2v.sh JOB --prompt "..." [--seconds 5] [--hq] [--seed N] [--steps 4]
#                         [--negative "..."] [--lora NAME] [--lora-strength 1.0] [--dry-run]
#   -> jobs/video/JOB/out.mp4
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

JOB="" PROMPT="" NEGATIVE="" SECONDS=5 HQ=0 SEED=42 STEPS=4 CFG=1.0 SHIFT=5.0
LORA="" LORA_STRENGTH=1.0 DRY_RUN=0

val() { [[ $# -ge 2 && "$2" != --* ]] || die "$1 needs a value"; printf '%s' "$2"; }
while (($#)); do
  case "$1" in
    --prompt)        PROMPT="$(val "$@")"; shift ;;
    --negative)      NEGATIVE="$(val "$@")"; shift ;;
    --seconds)       SECONDS="$(val "$@")"; shift ;;
    --hq)            HQ=1 ;;
    --seed)          SEED="$(val "$@")"; shift ;;
    --steps)         STEPS="$(val "$@")"; shift ;;
    --cfg)           CFG="$(val "$@")"; shift ;;
    --shift)         SHIFT="$(val "$@")"; shift ;;
    --lora)          LORA="$(val "$@")"; shift ;;
    --lora-strength) LORA_STRENGTH="$(val "$@")"; shift ;;
    --dry-run)       DRY_RUN=1 ;;
    -h|--help)       usage; exit 0 ;;
    --*)             usage; die "unknown option: $1" ;;
    *)               JOB="$1" ;;
  esac
  shift
done
[[ -n "$JOB" ]] || { usage; die "give a job name"; }
[[ "$JOB" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "job name: letters, digits, '_', '-', '.' only"
[[ -n "$PROMPT" ]] || die "--prompt is required"

DIR="$JOBS_DIR/video/$JOB"
mkdir -p "$DIR/logs"
command -v ffmpeg >/dev/null || die "ffmpeg is missing: run bin/setup.sh"

if ((HQ)); then W=1280; H=720; else W=832; H=480; fi
FRAMES=$(( SECONDS * 16 ))
FRAMES=$(( (FRAMES - 1) / 4 * 4 + 1 ))
((FRAMES < 17)) && FRAMES=17
((FRAMES > 81)) && FRAMES=81

args=(t2v --prompt "$PROMPT" --width "$W" --height "$H" --frames "$FRAMES" --seed "$SEED" \
      --steps "$STEPS" --cfg "$CFG" --shift "$SHIFT" --out-dir "$DIR/frames" --fast)
[[ -n "$NEGATIVE" ]] && args+=(--negative "$NEGATIVE")
[[ -n "$LORA" ]] && args+=(--lora "$LORA" --lora-strength "$LORA_STRENGTH")
((DRY_RUN)) && args+=(--dump "$DIR/logs/workflow-t2v.json")

if ((DRY_RUN == 0)); then
  [[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed: run bin/setup.sh --stage t2v"
  command -v nvidia-smi >/dev/null 2>&1 || die "no GPU visible: deploy a GPU pod"
  take_lock gpu "A GPU job (training or video)"
fi

log "[$JOB] t2v ${W}x${H}, $FRAMES frames, seed $SEED${LORA:+, LoRA $LORA}"
rm -rf "$DIR/frames"
WORKSPACE="$WS" COMFY_OUT="$COMFY_OUT" "$COMFY_VENV/bin/python" "$REPO_DIR/bin/comfy.py" "${args[@]}"
if ((DRY_RUN)); then exit 0; fi

ffmpeg -hide_banner -loglevel error -y -framerate 16 -i "$DIR/frames/frame_%05d.png" \
  -c:v libx264 -crf 16 -preset medium -pix_fmt yuv420p "$DIR/out.mp4"
ok "[$JOB] $DIR/out.mp4"
echo "  download: rsync -avP pod:$DIR/out.mp4 ./$JOB/"
