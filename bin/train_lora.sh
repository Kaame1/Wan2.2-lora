#!/usr/bin/env bash
# Train a Wan 2.2 (T2V A14B) LoRA of a person with musubi-tuner.
# One LoRA file is trained for both the high-noise and the low-noise model.
#
# Before: put 20-30 photos (+ optional .txt captions) in /workspace/jobs/train/NAME/images/
#
# Usage:
#   bash bin/train_lora.sh --name NAME --trigger WORD         captions (if missing) -> cache -> train -> previews
#   bash bin/train_lora.sh --name NAME --trigger WORD --caption-only   write missing captions, then stop
#   bash bin/train_lora.sh --name NAME --pick EPOCH           publish that epoch to /workspace/models/loras/NAME/
#   bash bin/train_lora.sh --name NAME --pick EPOCH --as NEW  publish it under another name (keep several epochs)
#   bash bin/train_lora.sh --name NAME --clean                free space: cache, resume states, unpicked epochs
#   bash bin/train_lora.sh --queue FILE [options]             train several in a row; FILE lines: "NAME TRIGGER"
#
# Training options [default]:
#   --epochs N [40]  --save-every N [5]  --lr X [2e-4]  --dim N [32]  --alpha N [16]
#   --resolution N [960]  --repeats N [1]  --shift X [3.0]  --seed N [42]
#   --mem auto|gpu|offload|swap:N [auto]  --no-previews  --recache  --restart  --dry-run
#
# Re-running the same command resumes an interrupted training from its last saved epoch.
# Own caption instruction: jobs/train/NAME/caption_prompt.txt; own preview prompts: jobs/train/NAME/preview_prompts.txt
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

usage() { sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

# Prompt for the captioning model. The trigger word is added in front afterwards,
# so the face itself stays undescribed and gets bound to the trigger.
CAPTION_PROMPT="Describe this photo in one or two plain English sentences for training an image model. \
Mention: clothing, hairstyle and hair color, pose and what the person is doing, facial expression, \
background and location, lighting, and camera framing (close-up, medium shot or full body). \
Do NOT describe facial features, face shape, eye color, skin, age, ethnicity or identity, and do not guess names. \
Refer to the subject as 'the person'. No lists, no markdown."

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
NAME="" TRIGGER="" MODE=train PICK_EPOCH="" QUEUE_FILE="" AS_NAME=""
EPOCHS=40 SAVE_EVERY=5 LR=2e-4 DIM=32 ALPHA=16 RES=960 REPEATS=1 SHIFT=3.0 SEED=42
MEM=auto PREVIEWS=1 RECACHE=0 RESTART=0 DRY_RUN=0
PASS_ARGS=()   # training options forwarded to every job of a --queue

val() { [[ $# -ge 2 && "$2" != --* ]] || die "$1 needs a value"; printf '%s' "$2"; }

while (($#)); do
  case "$1" in
    --name)         NAME="$(val "$@")"; shift ;;
    --trigger)      TRIGGER="$(val "$@")"; shift ;;
    --caption-only) MODE=caption ;;
    --pick)         MODE=pick; PICK_EPOCH="$(val "$@")"; shift ;;
    --as)           AS_NAME="$(val "$@")"; shift ;;
    --clean)        MODE=clean ;;
    --queue)        MODE=queue; QUEUE_FILE="$(val "$@")"; shift ;;
    --epochs)       EPOCHS="$(val "$@")";     PASS_ARGS+=("$1" "$2"); shift ;;
    --save-every)   SAVE_EVERY="$(val "$@")"; PASS_ARGS+=("$1" "$2"); shift ;;
    --lr)           LR="$(val "$@")";         PASS_ARGS+=("$1" "$2"); shift ;;
    --dim)          DIM="$(val "$@")";        PASS_ARGS+=("$1" "$2"); shift ;;
    --alpha)        ALPHA="$(val "$@")";      PASS_ARGS+=("$1" "$2"); shift ;;
    --resolution)   RES="$(val "$@")";        PASS_ARGS+=("$1" "$2"); shift ;;
    --repeats)      REPEATS="$(val "$@")";    PASS_ARGS+=("$1" "$2"); shift ;;
    --shift)        SHIFT="$(val "$@")";      PASS_ARGS+=("$1" "$2"); shift ;;
    --seed)         SEED="$(val "$@")";       PASS_ARGS+=("$1" "$2"); shift ;;
    --mem)          MEM="$(val "$@")";        PASS_ARGS+=("$1" "$2"); shift ;;
    --no-previews)  PREVIEWS=0; PASS_ARGS+=("$1") ;;
    --recache)      RECACHE=1;  PASS_ARGS+=("$1") ;;
    --restart)      RESTART=1;  PASS_ARGS+=("$1") ;;
    --dry-run)      DRY_RUN=1;  PASS_ARGS+=("$1") ;;
    -h|--help)      usage; exit 0 ;;
    *)              usage; die "unknown option: $1" ;;
  esac
  shift
done

is_int()   { [[ "$1" =~ ^[0-9]+$ ]]; }
is_float() { [[ "$1" =~ ^[0-9]*\.?[0-9]+([eE]-?[0-9]+)?$ ]]; }
for v in EPOCHS SAVE_EVERY DIM ALPHA RES REPEATS SEED; do
  is_int "${!v}" || die "$v must be a whole number, got '${!v}'"
done
is_float "$LR" || die "--lr must be a number, got '$LR'"
is_float "$SHIFT" || die "--shift must be a number, got '$SHIFT'"
[[ "$MEM" =~ ^(auto|gpu|offload|swap:[0-9]+)$ ]] || die "--mem must be auto, gpu, offload or swap:N"

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
PY="$MUSUBI_VENV/bin/python"
ACCELERATE="$MUSUBI_VENV/bin/accelerate"
MT="$MUSUBI_DIR/src/musubi_tuner"
DIT_LOW="$MODELS_DIR/diffusion_models/wan2.2_t2v_low_noise_14B_fp16.safetensors"
DIT_HIGH="$MODELS_DIR/diffusion_models/wan2.2_t2v_high_noise_14B_fp16.safetensors"
T5="$MODELS_DIR/text_encoders/models_t5_umt5-xxl-enc-bf16.pth"
VAE="$MODELS_DIR/vae/wan_2.1_vae.safetensors"

set_job_paths() {
  [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "--name: letters, digits, '_', '-', '.' only (got '$NAME')"
  JOB="$JOBS_DIR/train/$NAME"
  IMAGES="$JOB/images"
  CACHE="$JOB/cache"
  OUT="$JOB/output"
  STAMPS="$JOB/.stamps"
  TOML="$JOB/dataset.toml"
  LORA_DIR="$MODELS_DIR/loras/$NAME"
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
stamp_ok() { [[ -f "$1" && "$(cat "$1")" == "$2" ]]; }

run() {
  if ((DRY_RUN)); then
    printf '  [dry-run]'; printf ' %q' "$@"; printf '\n'
  else
    "$@"
  fi
}

require_gpu() {
  ((DRY_RUN)) && return 0
  command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1 \
    || die "no GPU visible. Deploy a GPU pod (48 GB: A40 / RTX A6000 / L40S)."
}

require_install() {
  ((DRY_RUN)) && return 0
  [[ -x "$PY" && -x "$ACCELERATE" && -d "$MT" ]] || die "musubi-tuner is not installed: run bin/setup.sh first"
  local f
  for f in "$DIT_LOW" "$DIT_HIGH" "$T5" "$VAE"; do
    [[ -f "$f" ]] || die "missing model $f: run bin/setup.sh"
  done
}

# Trigger: given once, remembered in job.env for --pick, resume and re-runs.
OLD_TRIGGER=""
load_trigger() {
  local saved=""
  if [[ -f "$JOB/job.env" ]]; then
    saved="$(sed -n 's/^TRIGGER=//p' "$JOB/job.env")"
  fi
  if [[ -z "$TRIGGER" ]]; then
    TRIGGER="$saved"
  elif [[ -n "$saved" && "$saved" != "$TRIGGER" ]]; then
    warn "trigger changed: $saved -> $TRIGGER (captions will be updated, cache rebuilt)"
    OLD_TRIGGER="$saved"
  fi
  [[ -n "$TRIGGER" ]] || die "--trigger WORD is required the first time for '$NAME'"
  [[ "$TRIGGER" =~ ^[A-Za-z0-9_-]+$ ]] || die "--trigger: one word of letters/digits (got '$TRIGGER')"
  mkdir -p "$JOB"
  printf 'TRIGGER=%s\n' "$TRIGGER" > "$JOB/job.env"
}

IMGS=()
collect_images() {
  [[ -d "$IMAGES" ]] || die "no photos: put them in $IMAGES (rsync -avP photos/ pod:$IMAGES/)"
  mapfile -t IMGS < <(find "$IMAGES" -maxdepth 1 -type f \
    \( -iname '*.jpg' -o -iname '*.jpeg' -o -iname '*.png' -o -iname '*.webp' -o -iname '*.bmp' \) | sort)
  ((${#IMGS[@]})) || die "no .jpg/.png/.webp photos in $IMAGES"
  if find "$IMAGES" -maxdepth 1 -iname '*.heic' | grep -q .; then
    warn "HEIC photos are ignored: convert them to .jpg first"
  fi
  log "photos: ${#IMGS[@]} in $IMAGES"
  ((${#IMGS[@]} >= 10)) || warn "fewer than 10 photos: the likeness will be weak (20-30 recommended)"
  ((${#IMGS[@]} <= 80)) || warn "more than 80 photos: training takes long; 20-40 good ones are enough"
}

caption_of() { printf '%s.txt' "${1%.*}"; }

# Download the captioning model to the container disk (falls back to the volume if it is too small).
CAPTIONER_FILE=""
CAPTIONER_TMP_ON_VOLUME=0
get_captioner() {
  local dir="$LOCAL_CACHE/captioner"
  mkdir -p "$dir"
  if (( $(free_bytes "$dir") < CAPTIONER_SIZE + 2000000000 )) && [[ "$(file_size "$dir/model.safetensors")" != "$CAPTIONER_SIZE" ]]; then
    warn "container disk too small for the captioner ($(human "$CAPTIONER_SIZE")): using the volume temporarily"
    dir="$WS/.cache/captioner"
    CAPTIONER_TMP_ON_VOLUME=1
    mkdir -p "$dir"
  fi
  CAPTIONER_FILE="$dir/model.safetensors"
  if [[ "$(file_size "$CAPTIONER_FILE")" == "$CAPTIONER_SIZE" ]]; then
    return 0
  fi
  log "downloading the captioning model $(human "$CAPTIONER_SIZE") (once per pod)"
  run hf_cli download "$CAPTIONER_REPO" "$CAPTIONER_PATH" --local-dir "$dir/stage" >/dev/null
  if ((DRY_RUN == 0)); then
    mv -f "$dir/stage/$CAPTIONER_PATH" "$CAPTIONER_FILE"
    rm -rf "$dir/stage"
  fi
}

step_captions() {
  local img missing=()
  for img in "${IMGS[@]}"; do
    [[ -s "$(caption_of "$img")" ]] || missing+=("$img")
  done
  if ((${#missing[@]})); then
    log "captions: ${#missing[@]} photos have no .txt, writing them with Qwen2.5-VL"
    if [[ -s "$JOB/caption_prompt.txt" ]]; then
      CAPTION_PROMPT="$(tr '\n' ' ' < "$JOB/caption_prompt.txt")"
      log "using your caption instruction from $JOB/caption_prompt.txt"
    fi
    require_gpu
    require_install
    get_captioner
    local tmp
    tmp="$(mktemp -d "$JOB/.captioning-XXXX")"
    for img in "${missing[@]}"; do ln -s "$img" "$tmp/"; done
    run "$PY" "$MT/caption_images_by_qwen_vl.py" --image_dir "$tmp" --model_path "$CAPTIONER_FILE" \
      --output_format text --max_new_tokens 160 --prompt "$CAPTION_PROMPT"
    local txt
    for txt in "$tmp"/*.txt; do
      if [[ -f "$txt" ]]; then mv -f "$txt" "$IMAGES/"; fi
    done
    rm -rf "$tmp"
    if ((CAPTIONER_TMP_ON_VOLUME)); then rm -rf "$WS/.cache/captioner"; fi
  else
    ok "captions: all ${#IMGS[@]} photos have .txt"
  fi

  # One line per caption, trigger first.
  local txt content changed=0
  for img in "${IMGS[@]}"; do
    txt="$(caption_of "$img")"
    [[ -f "$txt" ]] || continue
    content="$(tr '\r\n' '  ' < "$txt" | sed 's/  */ /g; s/^ //; s/ $//')"
    if [[ -n "$OLD_TRIGGER" ]]; then
      content="${content#"$OLD_TRIGGER, "}"
      content="${content#"$OLD_TRIGGER "}"
    fi
    if [[ "$content" != "$TRIGGER"* ]]; then
      content="$TRIGGER, $content"
    fi
    if [[ "$content" != "$(cat "$txt")" ]]; then
      printf '%s\n' "$content" > "$txt"
      changed=$((changed + 1))
    fi
  done
  ((changed == 0)) || log "captions: trigger '$TRIGGER' put in front of $changed captions"

  log "caption examples:"
  for img in "${IMGS[@]:0:3}"; do
    txt="$(caption_of "$img")"
    [[ -f "$txt" ]] || continue
    printf '  %s: %s\n' "$(basename "$img")" "$(cut -c1-200 "$txt")"
  done
}

write_dataset_toml() {
  cat > "$TOML" <<EOF
# Generated by bin/train_lora.sh
[general]
resolution = [$RES, $RES]
caption_extension = ".txt"
batch_size = 1
enable_bucket = true
bucket_no_upscale = false

[[datasets]]
image_directory = "$IMAGES"
cache_directory = "$CACHE"
num_repeats = $REPEATS
EOF
}

step_cache() {
  if ((RECACHE)); then rm -rf "$CACHE" "$STAMPS"; fi
  mkdir -p "$CACHE" "$STAMPS"
  local img_hash cap_hash
  img_hash="$(stat -c '%n %s %Y' "${IMGS[@]}" | sha1sum | cut -c1-16)"
  cap_hash="$(for img in "${IMGS[@]}"; do cat "$(caption_of "$img")" 2>/dev/null || true; done | sha1sum | cut -c1-16)"

  if stamp_ok "$STAMPS/latents" "res=$RES images=$img_hash"; then
    ok "latent cache up to date"
  else
    log "caching latents (VAE, ~1-2 min)"
    run "$PY" "$MT/wan_cache_latents.py" --dataset_config "$TOML" --vae "$VAE" --skip_existing
    ((DRY_RUN)) || echo "res=$RES images=$img_hash" > "$STAMPS/latents"
  fi

  if stamp_ok "$STAMPS/text" "captions=$cap_hash"; then
    ok "text cache up to date"
  else
    log "caching text embeddings (umT5, ~2-3 min)"
    run "$PY" "$MT/wan_cache_text_encoder_outputs.py" --dataset_config "$TOML" --t5 "$T5" --batch_size 16
    ((DRY_RUN)) || echo "captions=$cap_hash" > "$STAMPS/text"
  fi
}

MEM_FLAGS=()
choose_memory_mode() {
  local vram=0 ram mode="$MEM"
  vram="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ' || echo 0)"
  vram="${vram:-0}"
  ram="$(free -g | awk '/^Mem:/ {print $2}')"
  if [[ "$mode" == auto ]]; then
    if ((DRY_RUN && vram == 0)); then mode=gpu
    elif ((vram >= 44000)); then mode=gpu
    elif ((vram >= 22000)); then mode=swap:20
    else die "GPU has $((vram / 1024)) GB VRAM; Wan 14B training needs 24 GB+ (48 GB recommended)"
    fi
  fi
  case "$mode" in
    gpu)     MEM_FLAGS=() ;;                              # both DiTs in fp8 on the GPU (~30 GB)
    offload) MEM_FLAGS=(--offload_inactive_dit) ;;        # inactive DiT waits in RAM
    swap:*)  MEM_FLAGS=(--blocks_to_swap "${mode#swap:}") ;;
  esac
  log "memory mode: $mode (GPU $((vram / 1024)) GB, RAM ${ram} GB)"
}

write_preview_prompts() {
  local out="$JOB/.preview_prompts.txt"
  if [[ -f "$JOB/preview_prompts.txt" ]]; then
    # User prompts; {trigger} is replaced with the trigger word.
    sed "s/{trigger}/$TRIGGER/g" "$JOB/preview_prompts.txt" > "$out"
  else
    cat > "$out" <<EOF
$TRIGGER, close-up portrait photo, looking at the camera, soft window light, plain light gray background --w 640 --h 832 --f 1 --d 42 --s 20
$TRIGGER, medium shot photo, wearing a black leather jacket, standing on a city street at night with neon signs --w 640 --h 832 --f 1 --d 43 --s 20
$TRIGGER as a ninja in an orange and black jumpsuit with a metal forehead protector, spiky blond hair, standing on a rooftop of a traditional village, cinematic photo --w 832 --h 640 --f 1 --d 44 --s 20
EOF
  fi
  PREVIEW_FILE="$out"
}

latest_state() {
  find "$OUT" -maxdepth 1 -type d -name "$NAME-[0-9][0-9][0-9][0-9][0-9][0-9]-state" 2>/dev/null | sort | tail -1
}

step_train() {
  if ((RESTART)); then
    log "--restart: removing previous checkpoints in $OUT"
    rm -rf "$OUT"
  fi
  if [[ -f "$OUT/$NAME.safetensors" ]]; then
    ok "already trained ($OUT/$NAME.safetensors). Use --restart to train again."
    return 0
  fi
  mkdir -p "$OUT"

  local resume
  resume="$(latest_state)"
  if [[ -n "$resume" && -f "$JOB/train.env" ]]; then
    log "resuming from $(basename "$resume") with the original settings"
    # shellcheck disable=SC1091
    source "$JOB/train.env"
  else
    resume=""
    cat > "$JOB/train.env" <<EOF
EPOCHS=$EPOCHS
SAVE_EVERY=$SAVE_EVERY
LR=$LR
DIM=$DIM
ALPHA=$ALPHA
RES=$RES
REPEATS=$REPEATS
SHIFT=$SHIFT
SEED=$SEED
PHOTOS=${#IMGS[@]}
STARTED=$(date -Is)
EOF
  fi

  choose_memory_mode
  local steps=$(( ${#IMGS[@]} * REPEATS * EPOCHS ))
  # Rough A40 speed: 4-8 s per 960px step, ~20 s per preview image.
  local previews_min=$(( PREVIEWS * (EPOCHS / SAVE_EVERY + 1) * 3 * 20 / 60 ))
  log "training: ${#IMGS[@]} photos x $REPEATS repeats x $EPOCHS epochs = $steps steps"
  log "estimate on A40: $((steps * 4 / 60))-$((steps * 8 / 60)) min + ~${previews_min} min previews (first real run will tell)"

  local args=(
    "$MT/wan_train_network.py"
    --task t2v-A14B
    --dit "$DIT_LOW" --dit_high_noise "$DIT_HIGH"
    --dataset_config "$TOML"
    --sdpa --mixed_precision fp16 --fp8_base --fp8_scaled --gradient_checkpointing   # fp16 DiT files need fp16
    --optimizer_type adamw8bit --learning_rate "$LR"
    --network_module networks.lora_wan --network_dim "$DIM" --network_alpha "$ALPHA"
    --timestep_sampling shift --discrete_flow_shift "$SHIFT"
    --max_train_epochs "$EPOCHS" --save_every_n_epochs "$SAVE_EVERY"
    --save_state --save_last_n_epochs_state 1
    --seed "$SEED"
    --max_data_loader_n_workers 2 --persistent_data_loader_workers
    --output_dir "$OUT" --output_name "$NAME"
    "${MEM_FLAGS[@]}"
  )
  if ((PREVIEWS)); then
    write_preview_prompts
    args+=(--vae "$VAE" --t5 "$T5" --sample_prompts "$PREVIEW_FILE" --sample_every_n_epochs "$SAVE_EVERY")
    [[ -n "$resume" ]] || args+=(--sample_at_first)
  fi
  if [[ -n "$resume" ]]; then args+=(--resume "$resume"); fi

  export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
  if ! run "$ACCELERATE" launch --num_cpu_threads_per_process 1 --mixed_precision fp16 \
        --num_processes 1 --num_machines 1 --dynamo_backend no "${args[@]}"; then
    die "training failed. Send me the log: $RUN_LOG  (re-running the same command resumes from the last saved epoch)"
  fi
}

report() {
  local f epochs=()
  for f in "$OUT/$NAME"-[0-9][0-9][0-9][0-9][0-9][0-9].safetensors; do
    [[ -f "$f" ]] || continue
    f="${f##*-}"; epochs+=("$((10#${f%.safetensors}))")
  done
  [[ -f "$OUT/$NAME.safetensors" ]] && epochs+=("$(sed -n 's/^EPOCHS=//p' "$JOB/train.env" 2>/dev/null || echo final) (final)")
  ((${#epochs[@]})) || return 0
  local n_prev
  n_prev="$(find "$OUT" -path '*sample*' -type f \( -name '*.png' -o -name '*.jpg' -o -name '*.webp' \) 2>/dev/null | wc -l)"
  log "checkpoints (epochs): ${epochs[*]}"
  log "previews: $n_prev images in $OUT/sample"
  cat <<EOF

Next:
  1) Download the previews to your computer and compare the epochs:
       rsync -avP pod:$OUT/sample/ ./previews/$NAME/
  2) Publish the best epoch (most alike, still follows the prompt):
       bash $REPO_DIR/bin/train_lora.sh --name $NAME --pick EPOCH
EOF
}

step_pick() {
  is_int "$PICK_EPOCH" || die "--pick needs an epoch number"
  local total src
  total="$(sed -n 's/^EPOCHS=//p' "$JOB/train.env" 2>/dev/null || true)"
  src="$OUT/$NAME-$(printf '%06d' "$((10#$PICK_EPOCH))").safetensors"
  if [[ ! -f "$src" && "$PICK_EPOCH" == "$total" && -f "$OUT/$NAME.safetensors" ]]; then
    src="$OUT/$NAME.safetensors"     # musubi saves the last epoch without a number
  fi
  [[ -f "$src" ]] || die "no checkpoint for epoch $PICK_EPOCH in $OUT"
  [[ -f "$JOB/train.env" ]] || die "missing $JOB/train.env (was this LoRA trained with this script?)"
  load_trigger
  local pub="${AS_NAME:-$NAME}"
  [[ "$pub" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "--as: letters, digits, '_', '-', '.' only (got '$pub')"
  LORA_DIR="$MODELS_DIR/loras/$pub"
  mkdir -p "$LORA_DIR"
  cp -f "$src" "$LORA_DIR/$pub.safetensors"
  # shellcheck disable=SC1091
  source "$JOB/train.env"
  cat > "$LORA_DIR/info.json" <<EOF
{
  "name": "$pub",
  "trained_as": "$NAME",
  "trigger": "$TRIGGER",
  "epoch": $((10#$PICK_EPOCH)),
  "base_model": "Wan2.2 T2V A14B",
  "apply_to": ["high_noise", "low_noise"],
  "recommended_strength": [0.8, 1.0],
  "network_dim": $DIM,
  "network_alpha": $ALPHA,
  "resolution": $RES,
  "learning_rate": "$LR",
  "photos": ${PHOTOS:-0},
  "published": "$(date -Is)"
}
EOF
  ok "published $LORA_DIR/$pub.safetensors (epoch $PICK_EPOCH, $(human "$(file_size "$src")")); use it as --lora $pub"
  cat <<EOF

Back it up on your computer:
  rsync -avP pod:$LORA_DIR ~/wan/loras/
Free the training leftovers when you are sure:
  bash $REPO_DIR/bin/train_lora.sh --name $NAME --clean
EOF
}

step_clean() {
  [[ -d "$JOB" ]] || die "no job $JOB"
  local before keep="" f
  before="$(du -sb "$JOB" | cut -f1)"
  if [[ -f "$LORA_DIR/info.json" ]]; then
    keep="$(sed -n 's/.*"epoch": \([0-9]*\).*/\1/p' "$LORA_DIR/info.json")"
  else
    warn "no epoch published yet: keeping all checkpoints, removing only cache and resume states"
  fi
  rm -rf "$CACHE" "$STAMPS" "$JOB"/.captioning-*
  find "$OUT" -maxdepth 1 -type d -name '*-state' -exec rm -rf {} + 2>/dev/null || true
  if [[ -n "$keep" ]]; then
    # The last epoch is saved without a number, so the kept file may be NAME.safetensors.
    local keep_file
    keep_file="$OUT/$NAME-$(printf '%06d' "$keep").safetensors"
    [[ -f "$keep_file" ]] || keep_file="$OUT/$NAME.safetensors"
    for f in "$OUT/$NAME"-[0-9][0-9][0-9][0-9][0-9][0-9].safetensors "$OUT/$NAME.safetensors"; do
      if [[ -f "$f" && "$f" != "$keep_file" ]]; then rm -f "$f"; fi
    done
  fi
  ok "freed $(human $((before - $(du -sb "$JOB" | cut -f1)))). Kept: photos, captions, previews${keep:+, epoch $keep}."
}

step_queue() {
  [[ -f "$QUEUE_FILE" ]] || die "queue file not found: $QUEUE_FILE"
  local qname qtrigger rest failed=() done_=()
  while read -r qname qtrigger rest || [[ -n "$qname" ]]; do
    [[ -z "$qname" || "$qname" == \#* ]] && continue
    log "===== queue: $qname ($qtrigger) ====="
    if bash "${BASH_SOURCE[0]}" --name "$qname" --trigger "$qtrigger" "${PASS_ARGS[@]}" </dev/null; then
      done_+=("$qname")
    else
      warn "$qname failed, continuing with the next one"
      failed+=("$qname")
    fi
  done < "$QUEUE_FILE"
  log "queue finished. ok: ${done_[*]:-none}. failed: ${failed[*]:-none}"
  ((${#failed[@]} == 0))
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
if [[ "$MODE" == queue ]]; then
  ((DRY_RUN)) || take_lock gpu "A GPU job (training or video)"
  mkdir -p "$LOG_DIR"
  RUN_LOG="$LOG_DIR/train-queue-$(date +%Y%m%d-%H%M%S).log"
  exec > >(tee -a "$RUN_LOG") 2>&1
  step_queue
  exit $?
fi

[[ -n "$NAME" ]] || { usage; die "--name is required"; }
set_job_paths
mkdir -p "$JOB/logs"
RUN_LOG="$JOB/logs/$MODE-$(date +%Y%m%d-%H%M%S).log"
exec > >(tee -a "$RUN_LOG") 2>&1

case "$MODE" in
  pick)  step_pick ;;
  clean) step_clean ;;
  caption)
    load_trigger
    collect_images
    step_captions
    log "check/edit the captions, then train: bash $REPO_DIR/bin/train_lora.sh --name $NAME"
    ;;
  train)
    ((DRY_RUN)) || take_lock gpu "A GPU job (training or video)"
    load_trigger
    if [[ -n "$OLD_TRIGGER" ]]; then RECACHE=1; fi
    collect_images
    if ((DRY_RUN == 0)); then require_gpu; require_install; fi
    step_captions
    write_dataset_toml
    step_cache
    step_train
    report
    log "done in $((SECONDS / 60))m $((SECONDS % 60))s. Log: $RUN_LOG"
    ;;
esac
