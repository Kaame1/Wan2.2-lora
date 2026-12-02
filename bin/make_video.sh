#!/usr/bin/env bash
# Put yourself into a short video: Wan 2.2 Animate replaces the person you point at.
#
# 1) Copy a clip:    rsync -avP clip.mp4 pod:/workspace/jobs/video/JOB/clip.mp4
# 2) Prepare it:     bash bin/make_video.sh JOB --prep          (several at once: JOB1 JOB2 --prep)
#                    then open jobs/video/JOB/pick.html at home, click the person, copy the command
# 3) Make it:        bash bin/make_video.sh JOB --point X,Y --lora NAME [--ref-prompt "..."]
#               or:  bash bin/make_video.sh JOB --point X,Y --ref my_full_body_photo.jpg
#                    -> jobs/video/JOB/out.mp4 (original sound) + compare.mp4 (side by side)
#
# More:
#   bash bin/make_video.sh JOB --refs --lora NAME --ref-prompt "..." [--count 4]   reference pictures only
#   bash bin/make_video.sh --queue FILE     one job per line, e.g.  test01 --point 412,230 --lora me_v1
#   bash bin/make_video.sh --stop           stop the background ComfyUI
#
# Prep:  --hq (720p, default 480p)  --fps N [16]  --start SEC [0]  --max-seconds N [10]  --clip FILE
#        --lora NAME (pre-fills the command in pick.html)
# Video: --not X,Y (exclude a spot, repeatable)  --prompt TEXT  --seed N [42]  --steps N [6]  --relight X [1.0]
#        --identity X (experimental: person LoRA on Animate too)  --keep-frames  --dry-run
# Refs:  --ref-prompt TEXT  --ref-seed N [42]  --count N [4]  --fast
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

DEFAULT_REF_PROMPT="full body photo, standing straight and facing the camera, arms relaxed at the sides, \
plain light gray studio background, soft even lighting, sharp focus"
PAD_COLOR="0xDCDCDC"   # light gray, matches the default reference background

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
JOBS=() MODE=run QUEUE_FILE=""
HQ=0 FPS=16 START=0 MAX_SECONDS=10 CLIP=""
POINTS=() NOTS=() PROMPT="" SEED=42 STEPS=6 RELIGHT=1.0 IDENTITY=0 KEEP_FRAMES=0 DRY_RUN=0
LORA="" REF="" REF_PROMPT="" REF_SEED=42 COUNT=4 FAST=0

val() { [[ $# -ge 2 && "$2" != --* ]] || die "$1 needs a value"; printf '%s' "$2"; }

while (($#)); do
  case "$1" in
    --prep)        MODE=prep ;;
    --refs)        MODE=refs ;;
    --queue)       MODE=queue; QUEUE_FILE="$(val "$@")"; shift ;;
    --stop)        MODE=stop ;;
    --hq)          HQ=1 ;;
    --fps)         FPS="$(val "$@")"; shift ;;
    --start)       START="$(val "$@")"; shift ;;
    --max-seconds) MAX_SECONDS="$(val "$@")"; shift ;;
    --clip)        CLIP="$(val "$@")"; shift ;;
    --point)       POINTS+=("$(val "$@")"); shift ;;
    --not)         NOTS+=("$(val "$@")"); shift ;;
    --prompt)      PROMPT="$(val "$@")"; shift ;;
    --seed)        SEED="$(val "$@")"; shift ;;
    --steps)       STEPS="$(val "$@")"; shift ;;
    --relight)     RELIGHT="$(val "$@")"; shift ;;
    --identity)    IDENTITY="$(val "$@")"; shift ;;
    --keep-frames) KEEP_FRAMES=1 ;;
    --dry-run)     DRY_RUN=1 ;;
    --lora)        LORA="$(val "$@")"; shift ;;
    --ref)         REF="$(val "$@")"; shift ;;
    --ref-prompt)  REF_PROMPT="$(val "$@")"; shift ;;
    --ref-seed)    REF_SEED="$(val "$@")"; shift ;;
    --count)       COUNT="$(val "$@")"; shift ;;
    --fast)        FAST=1 ;;
    -h|--help)     usage; exit 0 ;;
    --*)           usage; die "unknown option: $1" ;;
    *)             JOBS+=("$1") ;;
  esac
  shift
done

is_int()   { [[ "$1" =~ ^[0-9]+$ ]]; }
is_num()   { [[ "$1" =~ ^[0-9]*\.?[0-9]+$ ]]; }
is_point() { [[ "$1" =~ ^[0-9]+,[0-9]+$ ]]; }
for v in FPS MAX_SECONDS SEED STEPS REF_SEED COUNT; do is_int "${!v}" || die "$v must be a whole number"; done
for v in START RELIGHT IDENTITY; do is_num "${!v}" || die "$v must be a number"; done
for p in "${POINTS[@]}" "${NOTS[@]}"; do is_point "$p" || die "points look like 412,230 (got '$p')"; done

COMFY_PY=("$COMFY_VENV/bin/python" "$REPO_DIR/bin/comfy.py")
export WORKSPACE="$WS" COMFY_OUT

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
job_dir() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "job name: letters, digits, '_', '-', '.' only (got '$1')"
  printf '%s/video/%s' "$JOBS_DIR" "$1"
}

ff() { ffmpeg -hide_banner -loglevel error -y "$@"; }

find_clip() {
  local dir="$1" f
  if [[ -n "$CLIP" ]]; then
    [[ -f "$CLIP" ]] && { printf '%s' "$CLIP"; return; }
    [[ -f "$dir/$CLIP" ]] && { printf '%s' "$dir/$CLIP"; return; }
    die "clip not found: $CLIP"
  fi
  for f in "$dir"/clip.*; do
    if [[ -f "$f" ]]; then printf '%s' "$f"; return; fi
  done
  die "no clip in $dir: rsync -avP your_video.mp4 pod:$dir/clip.mp4"
}

# Round to the nearest multiple of 16 (Wan needs it), at least 16.
round16() { awk -v x="$1" 'BEGIN { v = int((x + 8) / 16) * 16; if (v < 16) v = 16; print v }'; }

lora_trigger() {
  local info="$MODELS_DIR/loras/$1/info.json"
  [[ -f "$info" ]] || die "LoRA '$1' is not published: bash bin/train_lora.sh --name $1 --pick EPOCH"
  sed -n 's/.*"trigger": *"\([^"]*\)".*/\1/p' "$info"
}

load_job_env() {
  [[ -f "$1/job.env" ]] || die "job is not prepared yet: bash bin/make_video.sh $(basename "$1") --prep"
  # shellcheck disable=SC1091
  source "$1/job.env"
}

# ---------------------------------------------------------------------------
# --prep: normalize the clip and make the point picker
# ---------------------------------------------------------------------------
write_pick_html() {
  local dir="$1" job="$2" img64 lora="${LORA:-NAME}"
  img64="$(base64 -w0 "$dir/frame0.jpg")"
  cat > "$dir/pick.html" <<EOF
<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Выбор человека: $job</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 16px; background: #15181d; color: #e6e9ef; }
  .wrap { position: relative; display: inline-block; max-width: 100%; }
  img { display: block; max-width: 100%; cursor: crosshair; user-select: none; }
  .dot { position: absolute; width: 14px; height: 14px; margin: -9px 0 0 -9px; border-radius: 50%; border: 2px solid #fff; pointer-events: none; }
  .pos { background: #2ecc71; } .neg { background: #e74c3c; }
  code { display: block; background: #222831; padding: 10px 12px; border-radius: 8px; margin: 12px 0; white-space: pre-wrap; word-break: break-all; }
  button { font: inherit; padding: 6px 14px; margin-right: 8px; border-radius: 6px; border: 1px solid #556; background: #2a303a; color: inherit; cursor: pointer; }
  p { max-width: 70ch; }
</style></head><body>
<p><b>Клик</b> по человеку, которого заменить (зелёная точка; можно несколько точек на одном человеке).
<b>Shift + клик</b> — точка «не он» (красная): на соседа, если люди стоят близко.</p>
<div class="wrap" id="wrap"><img id="img" alt="frame 0" src="data:image/jpeg;base64,$img64"></div>
<code id="cmd">Кликни по человеку на кадре.</code>
<button id="copy">Скопировать команду</button><button id="clear">Сбросить точки</button>
<p>Команду вставь в терминал пода — или строкой в <b>queue.txt</b>, чтобы потом сделать много роликов подряд
(<code style="display:inline;padding:2px 6px">make_video.sh --queue queue.txt</code>).
Вместо <b>NAME</b> впиши имя своей LoRA (или задай его заранее: <i>--prep --lora имя</i>).</p>
<script>
  const img = document.getElementById("img"), wrap = document.getElementById("wrap"), cmd = document.getElementById("cmd");
  let pts = [];
  function render() {
    wrap.querySelectorAll(".dot").forEach(d => d.remove());
    pts.forEach(p => {
      const d = document.createElement("div");
      d.className = "dot " + (p.neg ? "neg" : "pos");
      d.style.left = (p.x / img.naturalWidth * img.clientWidth) + "px";
      d.style.top = (p.y / img.naturalHeight * img.clientHeight) + "px";
      wrap.appendChild(d);
    });
    const args = pts.map(p => (p.neg ? "--not " : "--point ") + p.x + "," + p.y).join(" ");
    cmd.textContent = pts.some(p => !p.neg)
      ? "bash /workspace/Wan2.2-lora/bin/make_video.sh $job " + args + " --lora $lora"
      : "Кликни по человеку на кадре.";
  }
  img.addEventListener("click", e => {
    const r = img.getBoundingClientRect();
    pts.push({ x: Math.round((e.clientX - r.left) * img.naturalWidth / r.width),
               y: Math.round((e.clientY - r.top) * img.naturalHeight / r.height), neg: e.shiftKey });
    render();
  });
  document.getElementById("clear").onclick = () => { pts = []; render(); };
  document.getElementById("copy").onclick = () => navigator.clipboard.writeText(cmd.textContent).catch(() => {});
  window.addEventListener("resize", render);
</script></body></html>
EOF
}

prep_job() {
  local job="$1" dir clip
  dir="$(job_dir "$job")"
  clip="$(find_clip "$dir")"
  log "[$job] prep $(basename "$clip")"

  local duration has_audio sw sh tmp
  duration="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$clip")"
  is_num "${duration:-x}" || die "cannot read the duration of $clip"
  has_audio=0
  if [[ -n "$(ffprobe -v error -select_streams a -show_entries stream=index -of csv=p=0 "$clip")" ]]; then has_audio=1; fi
  # Size after rotation metadata is applied (phone videos).
  tmp="$(mktemp --suffix=.png)"
  ff -ss "$START" -i "$clip" -frames:v 1 "$tmp"
  sw="$(ffprobe -v error -show_entries stream=width -of csv=p=0 "$tmp")"
  sh="$(ffprobe -v error -show_entries stream=height -of csv=p=0 "$tmp")"
  rm -f "$tmp"

  # Same picture area as 832x480 (or 1280x720 with --hq), source aspect ratio, multiples of 16.
  local area W H
  area=$(( HQ ? 1280 * 720 : 832 * 480 ))
  W="$(round16 "$(awk -v a="$area" -v w="$sw" -v h="$sh" 'BEGIN { print sqrt(a * w / h) }')")"
  H="$(round16 "$(awk -v W="$W" -v w="$sw" -v h="$sh" 'BEGIN { print W * h / w }')")"

  # Frames to use. A clip of up to 81 frames is made in one chunk and needs 4k+1 frames:
  # round up when the source has enough material (5 s -> 81 frames), otherwise down.
  local avail seconds frames up
  avail="$(awk -v d="$duration" -v s="$START" 'BEGIN { x = d - s; print (x > 0 ? int(x * '"$FPS"') : 0) }')"
  frames="$(awk -v d="$duration" -v s="$START" -v m="$MAX_SECONDS" -v f="$FPS" \
            'BEGIN { x = d - s; if (x > m) x = m; print (x > 0 ? int(x * f) : 0) }')"
  ((frames >= 17)) || die "clip too short after --start $START (need at least 1 second)"
  if ((frames <= 81)); then
    up=$(( (frames + 2) / 4 * 4 + 1 ))
    if ((up <= avail && up <= 81)); then frames=$up; else frames=$(( (frames - 1) / 4 * 4 + 1 )); fi
  fi
  seconds="$(awk -v n="$frames" -v f="$FPS" 'BEGIN { print n / f + 0.5 }')"

  ff -ss "$START" -i "$clip" -t "$seconds" -an \
     -vf "fps=$FPS,scale=$W:$H:force_original_aspect_ratio=increase:flags=lanczos,crop=$W:$H,setsar=1" \
     -frames:v "$frames" -c:v libx264 -crf 12 -preset fast -pix_fmt yuv420p "$dir/video.mp4"
  local got
  got="$(ffprobe -v error -count_frames -select_streams v:0 -show_entries stream=nb_read_frames -of csv=p=0 "$dir/video.mp4")"
  if ((got < frames)); then
    frames="$got"
    if ((frames <= 81)); then frames=$(( (frames - 1) / 4 * 4 + 1 )); fi
  fi
  rm -f "$dir/audio.m4a"
  if ((has_audio)); then
    ff -ss "$START" -i "$clip" -t "$(awk -v n="$frames" -v f="$FPS" 'BEGIN { print n / f }')" -vn \
       -c:a aac -b:a 192k "$dir/audio.m4a" || { warn "could not extract the sound"; has_audio=0; }
  fi
  ff -i "$dir/video.mp4" -frames:v 1 -q:v 2 "$dir/frame0.jpg"
  write_pick_html "$dir" "$job"
  cat > "$dir/job.env" <<EOF
W=$W
H=$H
FPS=$FPS
FRAMES=$frames
START=$START
HAS_AUDIO=$has_audio
EOF
  ok "[$job] ${W}x${H}, $FPS fps, $frames frames ($(awk -v n="$frames" -v f="$FPS" 'BEGIN { printf "%.1f", n / f }') s), sound: $( ((has_audio)) && echo yes || echo no)"
  echo "  pick the person: rsync -avP pod:$dir/pick.html ./ && open pick.html"
}

# ---------------------------------------------------------------------------
# Reference image
# ---------------------------------------------------------------------------
make_refs() {
  local out_dir="$1" count="$2" trigger prompt
  [[ -n "$LORA" ]] || die "--lora NAME is required to generate reference pictures"
  trigger="$(lora_trigger "$LORA")"
  prompt="${REF_PROMPT:-$DEFAULT_REF_PROMPT}"
  log "reference pictures: $count x 640x960, LoRA $LORA ($trigger)"
  local extra=()
  ((FAST)) && extra+=(--fast)
  ((DRY_RUN)) && extra+=(--dump "$out_dir/../logs/workflow-ref.json")
  mkdir -p "$out_dir" "$out_dir/../logs"
  "${COMFY_PY[@]}" ref --lora "$LORA" --trigger "$trigger" --prompt "$prompt" --count "$count" \
    --seed "$REF_SEED" --out-dir "$out_dir" "${extra[@]}"
}

resolve_ref() {
  local dir="$1"
  if [[ -n "$REF" ]]; then
    local src=""
    for src in "$REF" "$dir/$REF"; do [[ -f "$src" ]] && break; done
    [[ -f "$src" ]] || die "reference image not found: $REF"
    [[ "$(realpath "$src")" == "$(realpath -m "$dir/ref.png")" ]] || ff -i "$src" "$dir/ref.png"
  elif [[ -n "$LORA" ]]; then
    if [[ -n "$REF_PROMPT" || ! -f "$dir/ref.png" ]]; then
      make_refs "$dir/refs" 1
      ((DRY_RUN)) || ff -i "$dir/refs/ref_01.png" "$dir/ref.png"
    else
      log "using the existing $dir/ref.png (pass --ref-prompt to make a new one)"
    fi
  else
    die "say who to put in: --lora NAME (reference made from your LoRA) or --ref IMAGE"
  fi
  if ((DRY_RUN == 0)); then
    # Letterbox into the clip size: Wan Animate center-crops the reference otherwise.
    ff -i "$dir/ref.png" -vf "scale=$W:$H:force_original_aspect_ratio=decrease:flags=lanczos,pad=$W:$H:(ow-iw)/2:(oh-ih)/2:color=$PAD_COLOR" \
       "$dir/ref_padded.png"
  fi
}

# ---------------------------------------------------------------------------
# Main video step
# ---------------------------------------------------------------------------
run_job() {
  local job="$1" dir
  dir="$(job_dir "$job")"
  load_job_env "$dir"
  ((${#POINTS[@]})) || die "--point X,Y is required (open $dir/pick.html to get it)"
  mkdir -p "$dir/logs"
  resolve_ref "$dir"

  local args=(animate --video "$dir/video.mp4" --frames "$FRAMES" --width "$W" --height "$H"
              --ref "$dir/ref_padded.png" --seed "$SEED" --steps "$STEPS" --relight "$RELIGHT" --out-dir "$dir")
  local p
  for p in "${POINTS[@]}"; do args+=(--point "$p"); done
  for p in "${NOTS[@]}"; do args+=(--negative-point "$p"); done
  [[ -n "$PROMPT" ]] && args+=(--prompt "$PROMPT")
  if [[ "$IDENTITY" != 0 && -n "$LORA" ]]; then args+=(--identity-lora "$LORA" --identity-strength "$IDENTITY"); fi
  ((DRY_RUN)) && args+=(--dump "$dir/logs/workflow-animate.json")

  log "[$job] replacing the person at ${POINTS[*]} (${W}x${H}, $FRAMES frames, seed $SEED)"
  rm -rf "$dir/frames"
  "${COMFY_PY[@]}" "${args[@]}"
  ((DRY_RUN)) && return 0

  # Frames + original sound -> mp4; plus a side-by-side comparison with the source clip.
  local stamp out audio_in=() audio_map=()
  stamp="$(date +%Y%m%d-%H%M%S)"
  out="$dir/out_${stamp}_seed${SEED}.mp4"
  if ((HAS_AUDIO)) && [[ -f "$dir/audio.m4a" ]]; then
    audio_in=(-i "$dir/audio.m4a")
    # Cut to the exact video length (AAC padding must not drop or add frames).
    audio_map=(-map 1:a -c:a copy -t "$(awk -v n="$FRAMES" -v f="$FPS" 'BEGIN { print n / f }')")
  fi
  ff -framerate "$FPS" -i "$dir/frames/frame_%05d.png" "${audio_in[@]}" -map 0:v "${audio_map[@]}" \
     -c:v libx264 -crf 16 -preset medium -pix_fmt yuv420p "$out"
  cp -f "$out" "$dir/out.mp4"
  ff -i "$dir/video.mp4" -i "$out" -filter_complex "[0:v][1:v]hstack=inputs=2[v]" -map "[v]" -map '1:a?' \
     -c:v libx264 -crf 20 -preset fast -pix_fmt yuv420p -c:a copy "$dir/compare.mp4"
  ((KEEP_FRAMES)) || rm -rf "$dir/frames"
  ok "[$job] $out"
  cat <<EOF
  download: rsync -avP pod:$dir/out.mp4 pod:$dir/compare.mp4 pod:$dir/check_mask.png ./$job/
  check_mask.png shows (in black) who was replaced on the first frame.
EOF
}

run_queue() {
  [[ -f "$QUEUE_FILE" ]] || die "queue file not found: $QUEUE_FILE"
  local line ok_jobs=() failed=() args
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "${line//[[:space:]]/}" || "$line" =~ ^[[:space:]]*# ]] && continue
    eval "args=($line)"   # the queue file is yours: quotes work as in a shell
    # Lines may be full commands copied from pick.html: drop "bash .../make_video.sh".
    if [[ "${args[0]}" == bash && "${args[1]:-}" == *make_video.sh ]]; then args=("${args[@]:2}"); fi
    log "===== queue: ${args[0]} ====="
    if bash "${BASH_SOURCE[0]}" "${args[@]}" </dev/null; then
      ok_jobs+=("${args[0]}")
    else
      warn "${args[0]} failed, continuing"
      failed+=("${args[0]}")
    fi
  done < "$QUEUE_FILE"
  log "queue finished. ok: ${ok_jobs[*]:-none}. failed: ${failed[*]:-none}"
  ((${#failed[@]} == 0))
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
case "$MODE" in
  stop)
    "${COMFY_PY[@]}" stop
    exit 0
    ;;
  queue)
    ((DRY_RUN)) || take_lock gpu "A GPU job (training or video)"
    mkdir -p "$LOG_DIR"
    exec > >(tee -a "$LOG_DIR/video-queue-$(date +%Y%m%d-%H%M%S).log") 2>&1
    run_queue
    exit $?
    ;;
esac

((${#JOBS[@]})) || { usage; die "give a job name"; }
command -v ffmpeg >/dev/null || die "ffmpeg is missing: run bin/setup.sh"
if ((DRY_RUN == 0)) && [[ "$MODE" != prep ]]; then
  [[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed: run bin/setup.sh"
  command -v nvidia-smi >/dev/null 2>&1 || die "no GPU visible: deploy a GPU pod"
  take_lock gpu "A GPU job (training or video)"
fi

[[ "$MODE" != run || ${#JOBS[@]} -eq 1 ]] || die "make one video at a time (or use --queue)"
failed=()
for job in "${JOBS[@]}"; do
  dir="$(job_dir "$job")"
  mkdir -p "$dir/logs"
  # Each job runs in its own subshell (so one failure does not stop the others) and must not
  # be an `if` condition: bash ignores `set -e` there and would carry on after errors.
  set +e
  (
    set -e
    case "$MODE" in
      prep) prep_job "$job" ;;
      refs)
        make_refs "$dir/refs" "$COUNT"
        echo "  download: rsync -avP pod:$dir/refs/ ./$job-refs/   then use one: --ref refs/ref_02.png"
        ;;
      run) run_job "$job" ;;
    esac
  ) 2>&1 | tee -a "$dir/logs/$MODE-$(date +%Y%m%d-%H%M%S).log"
  status=${PIPESTATUS[0]}
  set -e
  ((status == 0)) || failed+=("$job")
done
log "done in $((SECONDS / 60))m $((SECONDS % 60))s${failed[*]:+. FAILED: ${failed[*]}}"
((${#failed[@]} == 0))
