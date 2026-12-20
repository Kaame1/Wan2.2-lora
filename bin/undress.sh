#!/usr/bin/env bash
# Undress a photo by inpainting: paint over the clothes, SDXL repaints skin there.
# The face, pose and background stay from the original photo.
#
# 1) Home: put the photo in the job dir as photo.*, then:
#      bash bin/undress.sh JOB --prep
#    open jobs/video/JOB/mask.html, paint the clothes white, download mask.png into the job dir.
# 2) Pod: rsync the job dir, then:
#      bash bin/undress.sh JOB
#    -> jobs/video/JOB/undressed.png (+ undressed_01..N.png variants)
#
# Usage:
#   bash bin/undress.sh JOB --prep [--auto-mask]
#   bash bin/undress.sh JOB [--prompt "..."] [--count 4] [--seed N] [--steps N] [--cfg N] [--grow N]
#                         [--long-side 1280] [--auto-mask] [--auto-prompt] [--no-controlnet]
#                         [--controlnet-strength 0.7] [--dilate 8]
#   bash bin/undress.sh JOB --dry-run
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '2,18p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

MODE=run JOB="" PROMPT="" NEGATIVE="" COUNT=4 SEED=42 STEPS=30 CFG=7.0 DENOISE=1.0 GROW=6 DRY_RUN=0
AUTO_MASK=0 AUTO_PROMPT=0 CONTROLNET=1 CN_STRENGTH=0.7 LONG_SIDE=1280 DILATE=12 SKIN_MATCH=1

val() { [[ $# -ge 2 && "$2" != --* ]] || die "$1 needs a value"; printf '%s' "$2"; }
while (($#)); do
  case "$1" in
    --prep)     MODE=prep ;;
    --prompt)   PROMPT="$(val "$@")"; shift ;;
    --negative) NEGATIVE="$(val "$@")"; shift ;;
    --count)    COUNT="$(val "$@")"; shift ;;
    --seed)     SEED="$(val "$@")"; shift ;;
    --steps)    STEPS="$(val "$@")"; shift ;;
    --cfg)      CFG="$(val "$@")"; shift ;;
    --denoise)  DENOISE="$(val "$@")"; shift ;;
    --grow)     GROW="$(val "$@")"; shift ;;
    --long-side) LONG_SIDE="$(val "$@")"; shift ;;
    --controlnet-strength) CN_STRENGTH="$(val "$@")"; shift ;;
    --dilate)   DILATE="$(val "$@")"; shift ;;
    --auto-mask) AUTO_MASK=1 ;;
    --auto-prompt) AUTO_PROMPT=1 ;;
    --no-controlnet) CONTROLNET=0 ;;
    --no-skin-match) SKIN_MATCH=0 ;;
    --dry-run)  DRY_RUN=1 ;;
    -h|--help)  usage; exit 0 ;;
    --*)        usage; die "unknown option: $1" ;;
    *)          JOB="$1" ;;
  esac
  shift
done
[[ -n "$JOB" ]] || { usage; die "give a job name"; }
[[ "$JOB" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "job name: letters, digits, '_', '-', '.' only"

DIR="$JOBS_DIR/video/$JOB"
mkdir -p "$DIR/logs"

find_photo() {
  local f
  for f in "$DIR"/photo.* "$DIR"/img.*; do
    if [[ -f "$f" ]]; then realpath "$f"; return; fi
  done
  die "no photo in $DIR: copy it as photo.jpg (or photo.png)"
}

write_mask_html() {
  local photo="$1" img64 mime="image/jpeg"
  if [[ "$photo" == *.png ]]; then mime="image/png"; fi
  img64="$(base64 -w0 "$photo")"
  cat > "$DIR/mask.html" <<EOF
<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Маска одежды: $JOB</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 16px; background: #15181d; color: #e6e9ef; }
  .wrap { position: relative; display: inline-block; max-width: 100%; }
  img, canvas { display: block; max-width: 100%; }
  img { user-select: none; }
  canvas { position: absolute; inset: 0; width: 100%; height: 100%; cursor: crosshair; touch-action: none; }
  code { display: block; background: #222831; padding: 10px 12px; border-radius: 8px; margin: 12px 0; white-space: pre-wrap; word-break: break-all; }
  button, label { font: inherit; padding: 6px 14px; margin: 6px 8px 6px 0; border-radius: 6px; border: 1px solid #556; background: #2a303a; color: inherit; cursor: pointer; }
  input[type=range] { vertical-align: middle; }
  p { max-width: 75ch; }
</style></head><body>
<p><b>Крась одежду белым</b> (это область, которую перерисуем). Чёрное — оставить как есть.
Ластик убирает лишнее. Кисть можно менять. Потом «Скачать mask.png» и положить файл в папку задания.</p>
<div class="wrap" id="wrap"><img id="img" alt="photo" src="data:$mime;base64,$img64"><canvas id="cv"></canvas></div>
<p>
  <label>Кисть <input id="size" type="range" min="4" max="120" value="40"></label>
  <button id="erase">Ластик: выкл</button>
  <button id="clear">Очистить</button>
  <button id="save">Скачать mask.png</button>
</p>
<code id="hint">Белым — одежда, которую убрать. Чёрным (ластиком) — поправить.</code>
<script>
  const img = document.getElementById("img"), cv = document.getElementById("cv"), ctx = cv.getContext("2d");
  const size = document.getElementById("size"), erase = document.getElementById("erase");
  let erasing = false, drawing = false, last = null;
  img.onload = () => { cv.width = img.naturalWidth; cv.height = img.naturalHeight; ctx.lineCap = ctx.lineJoin = "round"; };
  function pos(e) {
    const r = cv.getBoundingClientRect();
    return { x: (e.clientX - r.left) * cv.width / r.width, y: (e.clientY - r.top) * cv.height / r.height };
  }
  function stroke(a, b) {
    ctx.strokeStyle = erasing ? "#000" : "#fff";
    ctx.lineWidth = +size.value;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  cv.addEventListener("pointerdown", e => { drawing = true; last = pos(e); cv.setPointerCapture(e.pointerId); });
  cv.addEventListener("pointermove", e => { if (!drawing) return; const p = pos(e); stroke(last, p); last = p; });
  cv.addEventListener("pointerup", () => { drawing = false; });
  cv.addEventListener("pointerleave", () => { drawing = false; });
  erase.onclick = () => { erasing = !erasing; erase.textContent = "Ластик: " + (erasing ? "вкл" : "выкл"); };
  document.getElementById("clear").onclick = () => ctx.clearRect(0, 0, cv.width, cv.height);
  document.getElementById("save").onclick = () => {
    const out = document.createElement("canvas"); out.width = cv.width; out.height = cv.height;
    const o = out.getContext("2d"); o.fillStyle = "#000"; o.fillRect(0, 0, out.width, out.height); o.drawImage(cv, 0, 0);
    out.toBlob(b => { const a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = "mask.png"; a.click(); }, "image/png");
  };
</script></body></html>
EOF
}

make_auto_mask() {
  local photo="$1"
  [[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed: run bin/setup.sh --undress-only"
  log "[$JOB] auto-mask (segformer clothes)"
  WORKSPACE="$WS" "$COMFY_VENV/bin/python" "$REPO_DIR/bin/clothes_mask.py" \
    --image "$photo" --out "$DIR/mask.png" --skin-out "$DIR/skin_mask.png" \
    --model "$MODELS_DIR/hf/segformer_clothes" --dilate "$DILATE"
}

make_auto_prompt() {
  local photo="$1"
  [[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed: run bin/setup.sh --undress-only"
  log "[$JOB] auto-prompt (qwen2.5-vl)"
  WORKSPACE="$WS" "$COMFY_VENV/bin/python" "$REPO_DIR/bin/describe.py" \
    --image "$photo" --model "$MODELS_DIR/hf/qwen25vl3b"
}

if [[ "$MODE" == prep ]]; then
  photo="$(find_photo)"
  if ((AUTO_MASK)); then make_auto_mask "$photo"; fi
  write_mask_html "$photo"
  ok "[$JOB] mask.html written$( ((AUTO_MASK)) && echo ', mask.png generated' || true)"
  echo "  open it: rsync -avP pod:$DIR/mask.html ./ && open mask.html"
  echo "  paint the clothes, download mask.png, put it in $DIR, then run: bash bin/undress.sh $JOB"
  exit 0
fi

command -v ffmpeg >/dev/null || die "ffmpeg is missing: run bin/setup.sh"
photo="$(find_photo)"
mask="$DIR/mask.png"
if ((AUTO_MASK)) && [[ ! -f "$mask" ]]; then make_auto_mask "$photo"; fi
[[ -f "$mask" ]] || die "mask.png not found in $DIR: run --prep, paint the clothes and download mask.png"
if ((SKIN_MATCH)) && [[ ! -f "$DIR/skin_mask.png" ]]; then
  # Manual mask: still need a skin mask for the colour transfer.
  "$COMFY_VENV/bin/python" "$REPO_DIR/bin/clothes_mask.py" --image "$photo" \
    --out "$DIR/mask_auto.png" --skin-out "$DIR/skin_mask.png" \
    --model "$MODELS_DIR/hf/segformer_clothes" --dilate 0 >/dev/null
fi
if ((AUTO_PROMPT)) && [[ -z "$PROMPT" ]]; then
  caption="$(make_auto_prompt "$photo")"
  PROMPT="${caption}, nude, natural body, bare skin, natural pubic hair, realistic skin texture, same pose, same lighting, same background"
  log "[$JOB] prompt: $PROMPT"
fi

args=(inpaint --image "$(realpath "$photo")" --mask "$(realpath "$mask")" \
      --count "$COUNT" --seed "$SEED" --steps "$STEPS" --cfg "$CFG" --denoise "$DENOISE" \
      --grow "$GROW" --long-side "$LONG_SIDE" --out-dir "$DIR/undress")
if [[ -n "$PROMPT" ]]; then args+=(--prompt "$PROMPT"); fi
if [[ -n "$NEGATIVE" ]]; then args+=(--negative "$NEGATIVE"); fi
if ((CONTROLNET)); then
  args+=(--controlnet openpose_sdxl.safetensors --controlnet-strength "$CN_STRENGTH")
fi
if ((DRY_RUN)); then args+=(--dump "$DIR/logs/workflow-inpaint.json"); fi

if ((DRY_RUN == 0)); then
  [[ -x "$COMFY_VENV/bin/python" ]] || die "ComfyUI is not installed: run bin/setup.sh"
  command -v nvidia-smi >/dev/null 2>&1 || die "no GPU visible: deploy a GPU pod"
  take_lock gpu "A GPU job (training or video)"
fi

log "[$JOB] inpainting $(basename "$photo") ($COUNT variant(s), $STEPS steps)"
rm -rf "$DIR/undress"
WORKSPACE="$WS" COMFY_OUT="$COMFY_OUT" "$COMFY_VENV/bin/python" "$REPO_DIR/bin/comfy.py" "${args[@]}"
if ((DRY_RUN)); then exit 0; fi

if ((SKIN_MATCH)) && [[ -f "$DIR/skin_mask.png" ]]; then
  for f in "$DIR"/undress/undressed_*.png; do
    [[ -f "$f" ]] || continue
    base="$(basename "$f")"
    "$COMFY_VENV/bin/python" "$REPO_DIR/bin/skin_match.py" \
      --original "$photo" --generated "$f" --clothes-mask "$mask" \
      --skin-mask "$DIR/skin_mask.png" --out "$DIR/undress/matched_${base#undressed_}"
  done
  cp -f "$DIR/undress/matched_01.png" "$DIR/undressed.png"
else
  cp -f "$DIR/undress/undressed_01.png" "$DIR/undressed.png"
fi
ok "[$JOB] $DIR/undressed.png"
echo "  download: rsync -avP pod:$DIR/undressed.png pod:$DIR/undress/ ./$JOB/"
