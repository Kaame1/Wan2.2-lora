#!/usr/bin/env python3
"""Headless ComfyUI client for the pipeline.

Builds ComfyUI API workflows in code and runs them on a local ComfyUI server
(started in the background when it is not running yet).

Commands:
  ref      reference stills of a person LoRA (Wan 2.2 T2V A14B, 1 frame)
  animate  replace the selected person in a prepared clip (Wan 2.2 Animate)
  inpaint  repaint a masked area of a photo (SDXL, e.g. remove clothes)
  stop     stop the ComfyUI server that this script started

Run it with the ComfyUI venv:  /workspace/venvs/comfyui/bin/python bin/comfy.py ...
Every command accepts --dump FILE to only write the workflow JSON (no server needed).
"""
import argparse
import asyncio
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
WS = Path(os.environ.get("WORKSPACE", "/workspace"))
COMFY_URL = os.environ.get("COMFY_URL", "http://127.0.0.1:8188")
COMFY_OUT = Path(os.environ.get("COMFY_OUT", WS / "jobs" / ".comfy-output"))
PID_FILE = WS / ".state" / "comfyui.pid"
SERVER_LOG = WS / "logs" / "comfyui-server.log"

# Standard Wan 2.1/2.2 negative prompt (from the official ComfyUI templates).
WAN_NEGATIVE = (
    "色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，画作，画面，静止，整体发灰，最差质量，低质量，JPEG压缩残留，"
    "丑陋的，残缺的，多余的手指，画得不好的手部，画得不好的脸部，畸形的，毁容的，形态畸形的肢体，手指融合，"
    "静止不动的画面，杂乱的背景，三条腿，背景人很多，倒着走"
)

T2V_NEGATIVE = WAN_NEGATIVE + (
    ", clothes, dress, shirt, bra, panties, underwear, censored, mosaic, blurry, deformed, bad anatomy"
)

SDXL_NEGATIVE = (
    "clothes, dress, shirt, t-shirt, bra, panties, underwear, jeans, skirt, jacket, text, watermark, logo, "
    "shaved, hairless, smooth pubic area, deformed, bad anatomy, extra limbs, blurry, low quality"
)

# Model file names as listed in config/models.tsv.
T2V_HIGH = "wan2.2_t2v_high_noise_14B_fp16.safetensors"
T2V_LOW = "wan2.2_t2v_low_noise_14B_fp16.safetensors"
T2V_FAST_HIGH = "wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors"
T2V_FAST_LOW = "wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors"
ANIMATE_MODEL = "wan2.2_animate_14B_int8_convrot.safetensors"
ANIMATE_FAST_LORA = "lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors"
ANIMATE_RELIGHT_LORA = "wan2.2_animate_14B_relight_lora_bf16.safetensors"
TEXT_ENCODER = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
VAE = "wan_2.1_vae.safetensors"
CLIP_VISION = "clip_vision_h.safetensors"
SAM2 = "sam2.1_hiera_base_plus.safetensors"
VITPOSE = "vitpose-l-wholebody.onnx"
YOLO = "yolov10m.onnx"
INPAINT_MODEL = "juggernautXL_v9.safetensors"

# Wan Animate works in chunks: the first one is up to 81 frames, every next one
# re-uses the last 5 generated frames as motion context and adds 72 new frames.
CHUNK = 77
CONTINUE_FRAMES = 5


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ---------------------------------------------------------------------------
# Workflow graph builder (ComfyUI API format)
# ---------------------------------------------------------------------------
class Graph:
    def __init__(self):
        self.nodes = {}

    def add(self, class_type, title=None, **inputs):
        node_id = str(len(self.nodes) + 1)
        node = {"class_type": class_type, "inputs": inputs}
        if title:
            node["_meta"] = {"title": title}
        self.nodes[node_id] = node
        return node_id

    @staticmethod
    def out(node_id, slot=0):
        return [node_id, slot]


def text_encoders(g, positive, negative):
    clip = g.add("CLIPLoader", clip_name=TEXT_ENCODER, type="wan", device="default")
    pos = g.add("CLIPTextEncode", "positive", text=positive, clip=g.out(clip))
    neg = g.add("CLIPTextEncode", "negative", text=negative, clip=g.out(clip))
    return pos, neg


def lora_file(name):
    """LoRA name as ComfyUI lists it: published LoRAs live in loras/NAME/NAME.safetensors."""
    return name if name.endswith(".safetensors") else f"{name}/{name}.safetensors"


def build_ref(a):
    """Reference stills: Wan 2.2 T2V A14B, high-noise then low-noise model, 1 frame."""
    g = Graph()
    prompt = a.prompt if a.trigger in a.prompt else f"{a.trigger}, {a.prompt}"
    pos, neg = text_encoders(g, prompt, a.negative)
    vae = g.add("VAELoader", vae_name=VAE)
    # fp8 weights keep both 14B models in 48 GB of VRAM at once.
    models = []
    for unet, fast_lora, title in ((T2V_HIGH, T2V_FAST_HIGH, "high noise"), (T2V_LOW, T2V_FAST_LOW, "low noise")):
        m = g.add("UNETLoader", title, unet_name=unet, weight_dtype="fp8_e4m3fn")
        m = g.add("LoraLoaderModelOnly", f"{a.lora} ({title})", model=g.out(m),
                  lora_name=lora_file(a.lora), strength_model=a.strength)
        if a.fast:
            m = g.add("LoraLoaderModelOnly", f"lightx2v ({title})", model=g.out(m),
                      lora_name=fast_lora, strength_model=1.0)
        m = g.add("ModelSamplingSD3", model=g.out(m), shift=a.shift)
        models.append(m)
    steps, cfg = (4, 1.0) if a.fast else (a.steps, a.cfg)
    split = steps // 2
    latent = g.add("EmptyHunyuanLatentVideo", width=a.width, height=a.height, length=1, batch_size=a.count)
    high = g.add("KSamplerAdvanced", "high noise", model=g.out(models[0]), add_noise="enable", noise_seed=a.seed,
                 steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple",
                 positive=g.out(pos), negative=g.out(neg), latent_image=g.out(latent),
                 start_at_step=0, end_at_step=split, return_with_leftover_noise="enable")
    low = g.add("KSamplerAdvanced", "low noise", model=g.out(models[1]), add_noise="disable", noise_seed=a.seed,
                steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple",
                positive=g.out(pos), negative=g.out(neg), latent_image=g.out(high),
                start_at_step=split, end_at_step=10000, return_with_leftover_noise="disable")
    images = g.add("VAEDecode", samples=g.out(low), vae=g.out(vae))
    g.add("SaveImage", "refs", images=g.out(images), filename_prefix=f"pipeline/{a.run_id}/ref")
    return g.nodes


def build_t2v(a):
    """Wan 2.2 T2V A14B, high-noise then low-noise model, N frames (one chunk)."""
    g = Graph()
    pos, neg = text_encoders(g, a.prompt, a.negative)
    vae = g.add("VAELoader", vae_name=VAE)
    models = []
    for unet, fast_lora, title in ((T2V_HIGH, T2V_FAST_HIGH, "high noise"), (T2V_LOW, T2V_FAST_LOW, "low noise")):
        m = g.add("UNETLoader", title, unet_name=unet, weight_dtype="fp8_e4m3fn")
        if a.lora:
            m = g.add("LoraLoaderModelOnly", f"{a.lora} ({title})", model=g.out(m),
                      lora_name=lora_file(a.lora), strength_model=a.lora_strength)
        if a.fast:
            m = g.add("LoraLoaderModelOnly", f"lightx2v ({title})", model=g.out(m),
                      lora_name=fast_lora, strength_model=1.0)
        m = g.add("ModelSamplingSD3", model=g.out(m), shift=a.shift)
        models.append(m)
    steps, cfg = (4, 1.0) if a.fast else (a.steps, a.cfg)
    split = steps // 2
    latent = g.add("EmptyHunyuanLatentVideo", width=a.width, height=a.height, length=a.frames, batch_size=1)
    high = g.add("KSamplerAdvanced", "high noise", model=g.out(models[0]), add_noise="enable", noise_seed=a.seed,
                 steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple",
                 positive=g.out(pos), negative=g.out(neg), latent_image=g.out(latent),
                 start_at_step=0, end_at_step=split, return_with_leftover_noise="enable")
    low = g.add("KSamplerAdvanced", "low noise", model=g.out(models[1]), add_noise="disable", noise_seed=a.seed,
                steps=steps, cfg=cfg, sampler_name="euler", scheduler="simple",
                positive=g.out(pos), negative=g.out(neg), latent_image=g.out(high),
                start_at_step=split, end_at_step=10000, return_with_leftover_noise="disable")
    images = g.add("VAEDecode", samples=g.out(low), vae=g.out(vae))
    g.add("SaveImage", "frames", images=g.out(images), filename_prefix=f"pipeline/{a.run_id}/frame")
    return g.nodes


def build_inpaint(a):
    """SDXL inpainting: repaint the masked area (clothes) from the prompt, keep the rest."""
    g = Graph()
    ckpt = g.add("CheckpointLoaderSimple", ckpt_name=INPAINT_MODEL)
    photo = g.add("VHS_LoadImagePath", "photo", image=str(a.image), custom_width=a.width, custom_height=a.height)
    mask_img = g.add("VHS_LoadImagePath", "mask", image=str(a.mask), custom_width=a.width, custom_height=a.height)
    mask = g.add("ImageToMask", image=g.out(mask_img), channel="red")
    pos = g.add("CLIPTextEncode", "positive", text=a.prompt, clip=g.out(ckpt, 1))
    neg = g.add("CLIPTextEncode", "negative", text=a.negative, clip=g.out(ckpt, 1))
    if a.controlnet:
        # OpenPose ControlNet keeps the original skeleton, so arms/legs stay where they were.
        pose = g.add("OpenposePreprocessor", "pose", image=g.out(photo), detect_hand="enable",
                     detect_body="enable", detect_face="enable", resolution=max(a.width, a.height),
                     scale_stick_for_xinsr_cn="disable")
        cn = g.add("ControlNetLoader", control_net_name=a.controlnet)
        applied = g.add("ControlNetApplyAdvanced", "controlnet", positive=g.out(pos), negative=g.out(neg),
                        control_net=g.out(cn), image=g.out(pose), strength=a.controlnet_strength,
                        start_percent=a.controlnet_start, end_percent=a.controlnet_end)
        pos_in, neg_in = g.out(applied, 0), g.out(applied, 1)
    else:
        pos_in, neg_in = g.out(pos), g.out(neg)
    latent = g.add("VAEEncodeForInpaint", pixels=g.out(photo), vae=g.out(ckpt, 2), mask=g.out(mask),
                   grow_mask_by=a.grow)
    if a.count > 1:
        latent = g.add("RepeatLatentBatch", samples=g.out(latent), amount=a.count)
    sampled = g.add("KSampler", model=g.out(ckpt), seed=a.seed, steps=a.steps, cfg=a.cfg,
                    sampler_name=a.sampler, scheduler=a.scheduler, positive=pos_in, negative=neg_in,
                    latent_image=g.out(latent), denoise=a.denoise)
    decoded = g.add("VAEDecode", samples=g.out(sampled), vae=g.out(ckpt, 2))
    g.add("SaveImage", "inpaint", images=g.out(decoded), filename_prefix=f"pipeline/{a.run_id}/undress")
    return g.nodes


def image_size(path, long_side=1024, step=64):
    """Portrait/landscape size for SDXL: long side ~1024, both sides multiples of 64."""
    from PIL import Image
    with Image.open(path) as im:
        w, h = im.size
    scale = long_side / max(w, h)
    return (max(step, round(w * scale / step) * step), max(step, round(h * scale / step) * step))


def points_json(points):
    out = []
    for p in points:
        x, y = (round(float(v)) for v in p.split(","))
        out.append({"x": x, "y": y})
    return json.dumps(out)


def wan_length(n):
    """Smallest valid Wan length (4k+1) that is >= n."""
    return 4 * math.ceil((max(n, 1) - 1) / 4) + 1


def chunk_plan(frames):
    """Lengths of the generation chunks for a clip of `frames` frames.

    Each later chunk starts with CONTINUE_FRAMES frames of context and adds length - CONTINUE_FRAMES
    new frames; the last chunk is only as long as needed. Extra frames are trimmed at the end.
    """
    if frames <= 81:
        return [wan_length(frames)]
    plan, covered = [CHUNK], CHUNK
    while covered < frames:
        new = min(frames - covered, CHUNK - CONTINUE_FRAMES)
        length = wan_length(new + CONTINUE_FRAMES)
        plan.append(length)
        covered += length - CONTINUE_FRAMES
    return plan


def build_animate(a):
    """Wan 2.2 Animate, replace mode: the selected person becomes the reference character."""
    g = Graph()
    W, H = a.width, a.height
    video = g.add("VHS_LoadVideoPath", "clip", video=str(a.video), force_rate=0, custom_width=0, custom_height=0,
                  frame_load_cap=a.frames, skip_first_frames=0, select_every_nth=1, format="None")
    frames = g.out(video)

    # 1. Track the chosen person through the clip (points are on frame 0).
    sam = g.add("DownloadAndLoadSAM2Model", model=SAM2, segmentor="video", device="cuda", precision="fp16")
    seg_inputs = dict(sam2_model=g.out(sam), image=frames, keep_model_loaded=False,
                      coordinates_positive=points_json(a.point), individual_objects=False)
    if a.negative_point:
        seg_inputs["coordinates_negative"] = points_json(a.negative_point)
    person = g.add("Sam2Segmentation", "selected person", **seg_inputs)

    # 2. Pose + face of that person only: everything else is painted black first,
    #    so the detector cannot jump to another person in the frame.
    wide = g.add("GrowMaskWithBlur", mask=g.out(person), expand=24, incremental_expandrate=0.0, tapered_corners=True,
                 flip_input=False, blur_radius=0.0, lerp_alpha=1.0, decay_factor=1.0, fill_holes=True)
    isolated = g.add("DrawMaskOnImage", "only the selected person", image=frames, mask=g.out(wide, 1),
                     color="0, 0, 0", device="cpu")
    pose_model = g.add("OnnxDetectionModelLoader", vitpose_model=VITPOSE, yolo_model=YOLO,
                       onnx_device="CUDAExecutionProvider")
    det = g.add("PoseAndFaceDetection", model=g.out(pose_model), images=g.out(isolated), width=W, height=H,
                face_padding=0)
    pose = g.add("DrawViTPose", pose_data=g.out(det, 0), width=W, height=H, retarget_padding=16,
                 body_stick_width=-1, hand_stick_width=-1, draw_head=True)
    face = g.out(det, 1)

    # 3. Replace mode: the person's area becomes a blocky mask, the rest stays as background.
    grown = g.add("GrowMaskWithBlur", mask=g.out(person), expand=10, incremental_expandrate=0.0, tapered_corners=True,
                  flip_input=False, blur_radius=0.0, lerp_alpha=1.0, decay_factor=1.0, fill_holes=False)
    char_mask = g.add("BlockifyMask", "character mask", masks=g.out(grown), block_size=32, device="cpu")
    background = g.add("DrawMaskOnImage", "background", image=frames, mask=g.out(char_mask), color="0, 0, 0",
                       device="cpu")

    # Quick-look PNGs of frame 0, to check that the right person was picked.
    for src, name in ((g.out(background), "check_mask"), (g.out(pose), "check_pose"), (face, "check_face")):
        first = g.add("ImageFromBatch", image=src, batch_index=0, length=1)
        g.add("SaveImage", name, images=g.out(first), filename_prefix=f"pipeline/{a.run_id}/{name}")

    # 4. Reference character, text and model.
    ref = g.add("VHS_LoadImagePath", "reference", image=str(a.ref), custom_width=0, custom_height=0)
    clip_vision = g.add("CLIPVisionLoader", clip_name=CLIP_VISION)
    ref_embed = g.add("CLIPVisionEncode", clip_vision=g.out(clip_vision), image=g.out(ref), crop="none")
    pos, neg = text_encoders(g, a.prompt, a.negative)
    vae = g.add("VAELoader", vae_name=VAE)
    model = g.add("UNETLoader", unet_name=ANIMATE_MODEL, weight_dtype="default")
    model = g.add("LoraLoaderModelOnly", "lightx2v", model=g.out(model), lora_name=ANIMATE_FAST_LORA,
                  strength_model=1.0)
    model = g.add("LoraLoaderModelOnly", "relight", model=g.out(model), lora_name=ANIMATE_RELIGHT_LORA,
                  strength_model=a.relight)
    if a.identity_lora and a.identity_strength > 0:
        model = g.add("LoraLoaderModelOnly", "identity", model=g.out(model),
                      lora_name=lora_file(a.identity_lora), strength_model=a.identity_strength)
    model = g.add("ModelSamplingSD3", model=g.out(model), shift=a.shift)

    # 5. Generate chunk by chunk.
    acc = None
    prev = None
    for i, length in enumerate(chunk_plan(a.frames)):
        wav_inputs = dict(
            positive=g.out(pos), negative=g.out(neg), vae=g.out(vae), width=W, height=H, length=length,
            batch_size=1, continue_motion_max_frames=CONTINUE_FRAMES,
            video_frame_offset=g.out(prev, 5) if prev else 0,
            clip_vision_output=g.out(ref_embed), reference_image=g.out(ref), face_video=face,
            pose_video=g.out(pose), background_video=g.out(background), character_mask=g.out(char_mask),
        )
        if acc:
            wav_inputs["continue_motion"] = g.out(acc)
        wav = g.add("WanAnimateToVideo", f"chunk {i + 1}", **wav_inputs)
        sampled = g.add("KSampler", f"chunk {i + 1}", model=g.out(model), seed=a.seed + i, steps=a.steps, cfg=a.cfg,
                        sampler_name="euler", scheduler="simple", positive=g.out(wav, 0), negative=g.out(wav, 1),
                        latent_image=g.out(wav, 2), denoise=1.0)
        trimmed = g.add("TrimVideoLatent", samples=g.out(sampled), trim_amount=g.out(wav, 3))
        decoded = g.add("VAEDecode", samples=g.out(trimmed), vae=g.out(vae))
        new = g.add("ImageFromBatch", image=g.out(decoded), batch_index=g.out(wav, 4), length=4096)
        acc = new if acc is None else g.add("ImageBatch", image1=g.out(acc), image2=g.out(new))
        prev = wav

    final = g.add("ImageFromBatch", "exact length", image=g.out(acc), batch_index=0, length=a.frames)
    g.add("SaveImage", "frames", images=g.out(final), filename_prefix=f"pipeline/{a.run_id}/frame")
    return g.nodes


# ---------------------------------------------------------------------------
# Server control and execution
# ---------------------------------------------------------------------------
def server_up():
    try:
        with urllib.request.urlopen(f"{COMFY_URL}/system_stats", timeout=3):
            return True
    except OSError:  # connection refused, timeout, HTTP error
        return False


def ensure_server(timeout=600):
    if server_up():
        return
    log(f"starting ComfyUI in the background (log: {SERVER_LOG})")
    SERVER_LOG.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(SERVER_LOG, "ab") as out:
        proc = subprocess.Popen(["bash", str(REPO_DIR / "bin" / "comfyui.sh")], stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
    PID_FILE.write_text(str(proc.pid))
    start = time.time()
    while time.time() - start < timeout:
        if proc.poll() is not None:
            sys.exit(f"ComfyUI exited during startup, see {SERVER_LOG}")
        if server_up():
            log(f"ComfyUI is up after {int(time.time() - start)} s")
            return
        time.sleep(2)
    sys.exit(f"ComfyUI did not start in {timeout} s, see {SERVER_LOG}")


def stop_server():
    if not PID_FILE.exists():
        print("no ComfyUI started by this script")
        return
    pid = int(PID_FILE.read_text().strip())
    try:
        os.killpg(pid, signal.SIGTERM)
        print(f"stopped ComfyUI (pid {pid})")
    except ProcessLookupError:
        print("ComfyUI was not running")
    PID_FILE.unlink(missing_ok=True)


async def run_graph(nodes):
    import aiohttp  # available in the ComfyUI venv

    client_id = uuid.uuid4().hex
    ws_url = COMFY_URL.replace("http", "ws", 1) + f"/ws?clientId={client_id}"
    titles = {nid: n.get("_meta", {}).get("title") or n["class_type"] for nid, n in nodes.items()}
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url, max_msg_size=0) as ws:
            async with session.post(f"{COMFY_URL}/prompt", json={"prompt": nodes, "client_id": client_id}) as r:
                body = await r.json(content_type=None)
            if r.status != 200 or "prompt_id" not in body:
                print(json.dumps(body, indent=1, ensure_ascii=False)[:4000], file=sys.stderr)
                sys.exit("ComfyUI rejected the workflow (see the errors above)")
            prompt_id = body["prompt_id"]
            last_print = 0.0
            async for msg in ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                event = json.loads(msg.data)
                kind, data = event.get("type"), event.get("data", {})
                if data.get("prompt_id") not in (None, prompt_id):
                    continue
                if kind == "executing":
                    if data.get("node") is None:
                        break
                    log(f"  {titles.get(data['node'], data['node'])}")
                elif kind == "progress" and time.time() - last_print > 5:
                    last_print = time.time()
                    log(f"    step {data.get('value')}/{data.get('max')}")
                elif kind == "execution_error":
                    node = titles.get(str(data.get("node_id")), data.get("node_type"))
                    sys.exit(f"ComfyUI failed in '{node}': {data.get('exception_message', '').strip()}\n"
                             f"Server log: {SERVER_LOG}")
                elif kind == "execution_success":
                    break
        async with session.get(f"{COMFY_URL}/history/{prompt_id}") as r:
            history = await r.json(content_type=None)
    return history[prompt_id]["outputs"]


def saved_files(outputs, nodes, title):
    files = []
    for nid, out in outputs.items():
        if nodes.get(nid, {}).get("_meta", {}).get("title") != title:
            continue
        for img in out.get("images", []):
            files.append(COMFY_OUT / img.get("subfolder", "") / img["filename"])
    return sorted(files)


def execute(nodes, args):
    if args.dump:
        Path(args.dump).write_text(json.dumps(nodes, indent=1, ensure_ascii=False))
        log(f"workflow written to {args.dump}")
        return None
    ensure_server()
    started = time.time()
    outputs = asyncio.run(run_graph(nodes))
    log(f"finished in {int(time.time() - started)} s")
    return outputs


def collect(outputs, nodes, title, dest_dir, pattern):
    """Move the PNGs of one SaveImage node into dest_dir, renamed by pattern (e.g. 'frame_{:05d}.png')."""
    files = saved_files(outputs, nodes, title)
    dest_dir.mkdir(parents=True, exist_ok=True)
    result = []
    for i, src in enumerate(files, 1):
        dst = dest_dir / pattern.format(i)
        shutil.move(str(src), dst)
        result.append(dst)
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("ref", help="reference stills of a person LoRA")
    r.add_argument("--lora", required=True, help="published LoRA name (models/loras/NAME/)")
    r.add_argument("--trigger", required=True)
    r.add_argument("--prompt", required=True)
    r.add_argument("--negative", default=WAN_NEGATIVE)
    r.add_argument("--width", type=int, default=640)
    r.add_argument("--height", type=int, default=960)
    r.add_argument("--count", type=int, default=4)
    r.add_argument("--seed", type=int, default=42)
    r.add_argument("--steps", type=int, default=20)
    r.add_argument("--cfg", type=float, default=3.5)
    r.add_argument("--shift", type=float, default=5.0)
    r.add_argument("--strength", type=float, default=1.0, help="LoRA strength")
    r.add_argument("--fast", action="store_true", help="LightX2V 4-step mode")
    r.add_argument("--out-dir", type=Path, required=True)
    r.add_argument("--dump", help="only write the workflow JSON to this file")

    t = sub.add_parser("t2v", help="text-to-video with Wan 2.2 T2V (one chunk)")
    t.add_argument("--prompt", required=True)
    t.add_argument("--negative", default=T2V_NEGATIVE)
    t.add_argument("--width", type=int, default=832)
    t.add_argument("--height", type=int, default=480)
    t.add_argument("--frames", type=int, default=81, help="4k+1 frames (81 = ~5 s at 16 fps)")
    t.add_argument("--seed", type=int, default=42)
    t.add_argument("--steps", type=int, default=4)
    t.add_argument("--cfg", type=float, default=1.0)
    t.add_argument("--shift", type=float, default=5.0)
    t.add_argument("--lora", default="", help="optional LoRA name (models/loras/NAME)")
    t.add_argument("--lora-strength", type=float, default=1.0)
    t.add_argument("--fast", action="store_true", help="LightX2V 4-step mode (recommended)")
    t.add_argument("--out-dir", type=Path, required=True)
    t.add_argument("--dump", help="only write the workflow JSON to this file")

    a = sub.add_parser("animate", help="replace the selected person in a prepared clip")
    a.add_argument("--video", type=Path, required=True, help="prepared clip (exact size, fps and frame count)")
    a.add_argument("--frames", type=int, required=True)
    a.add_argument("--width", type=int, required=True)
    a.add_argument("--height", type=int, required=True)
    a.add_argument("--ref", type=Path, required=True, help="reference image, already padded to width x height")
    a.add_argument("--point", action="append", required=True, help="x,y on frame 0 inside the person to replace")
    a.add_argument("--negative-point", action="append", default=[], help="x,y on someone/something to exclude")
    a.add_argument("--prompt", default="the person moves naturally, realistic video, natural lighting")
    a.add_argument("--negative", default=WAN_NEGATIVE)
    a.add_argument("--seed", type=int, default=42)
    a.add_argument("--steps", type=int, default=6)
    a.add_argument("--cfg", type=float, default=1.0)
    a.add_argument("--shift", type=float, default=8.0)
    a.add_argument("--relight", type=float, default=1.0, help="strength of the relight LoRA (0 = off)")
    a.add_argument("--identity-lora", default="", help="experimental: person LoRA applied to the Animate model")
    a.add_argument("--identity-strength", type=float, default=0.0)
    a.add_argument("--out-dir", type=Path, required=True)
    a.add_argument("--dump", help="only write the workflow JSON to this file")

    i = sub.add_parser("inpaint", help="SDXL inpainting: repaint the masked area (e.g. remove clothes)")
    i.add_argument("--image", type=Path, required=True, help="source photo")
    i.add_argument("--mask", type=Path, required=True, help="white = repaint, black = keep")
    i.add_argument("--prompt", default="nude, natural body, bare skin, natural pubic hair, photorealistic, same pose, same background")
    i.add_argument("--negative", default=SDXL_NEGATIVE)
    i.add_argument("--width", type=int, default=0, help="0 = compute from the photo (long side 1024)")
    i.add_argument("--height", type=int, default=0)
    i.add_argument("--steps", type=int, default=30)
    i.add_argument("--cfg", type=float, default=7.0)
    i.add_argument("--sampler", default="dpmpp_2m")
    i.add_argument("--scheduler", default="karras")
    i.add_argument("--denoise", type=float, default=1.0)
    i.add_argument("--grow", type=int, default=6, help="expand the mask by N pixels")
    i.add_argument("--long-side", type=int, default=1280, help="inpaint resolution (long side)")
    i.add_argument("--controlnet", default="", help="ControlNet file under models/controlnet (empty = off)")
    i.add_argument("--controlnet-strength", type=float, default=0.7)
    i.add_argument("--controlnet-start", type=float, default=0.0)
    i.add_argument("--controlnet-end", type=float, default=1.0)
    i.add_argument("--seed", type=int, default=42)
    i.add_argument("--count", type=int, default=1, help="variants (different noise per batch item)")
    i.add_argument("--out-dir", type=Path, required=True)
    i.add_argument("--dump", help="only write the workflow JSON to this file")

    sub.add_parser("stop", help="stop the ComfyUI server started by this script")
    args = p.parse_args()

    if args.cmd == "stop":
        stop_server()
        return
    args.run_id = uuid.uuid4().hex[:12]

    if args.cmd == "ref":
        nodes = build_ref(args)
        outputs = execute(nodes, args)
        if outputs is not None:
            files = collect(outputs, nodes, "refs", args.out_dir, "ref_{:02d}.png")
            log(f"{len(files)} reference images in {args.out_dir}")
    elif args.cmd == "t2v":
        if args.frames < 1 or (args.frames - 1) % 4:
            sys.exit("--frames must be 4k+1 (e.g. 81)")
        if args.width % 16 or args.height % 16:
            sys.exit("--width/--height must be multiples of 16")
        log(f"t2v {args.width}x{args.height}, {args.frames} frames, {args.steps} steps, seed {args.seed}")
        nodes = build_t2v(args)
        outputs = execute(nodes, args)
        if outputs is not None:
            files = collect(outputs, nodes, "frames", args.out_dir, "frame_{:05d}.png")
            log(f"{len(files)} frames in {args.out_dir}")
    elif args.cmd == "inpaint":
        if not args.dump:
            for path in (args.image, args.mask):
                if not path.is_file():
                    sys.exit(f"missing input file: {path}")
        if not args.width or not args.height:
            args.width, args.height = image_size(args.image, args.long_side)
        log(f"inpaint {args.image.name} at {args.width}x{args.height}, {args.count} variant(s)")
        nodes = build_inpaint(args)
        outputs = execute(nodes, args)
        if outputs is not None:
            files = collect(outputs, nodes, "inpaint", args.out_dir, "undressed_{:02d}.png")
            log(f"{len(files)} image(s) in {args.out_dir}")
    else:
        for path in (args.video, args.ref):
            if not args.dump and not path.is_file():
                sys.exit(f"missing input file: {path}")
        chunks = chunk_plan(args.frames)
        log(f"{args.frames} frames at {args.width}x{args.height}: {len(chunks)} chunk(s) {chunks}")
        nodes = build_animate(args)
        outputs = execute(nodes, args)
        if outputs is not None:
            for name in ("check_mask", "check_pose", "check_face"):
                collect(outputs, nodes, name, args.out_dir, name + ".png")
            frames = collect(outputs, nodes, "frames", args.out_dir / "frames", "frame_{:05d}.png")
            log(f"{len(frames)} frames in {args.out_dir / 'frames'}")
            if len(frames) != args.frames:
                sys.exit(f"expected {args.frames} frames, got {len(frames)}")


if __name__ == "__main__":
    main()
