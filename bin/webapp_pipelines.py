"""Pipeline adapter for the web panel: three scenarios on top of bin/*.sh.

The web app (bin/webapp.py) imports this module once at startup and never reloads it:
restart the server after editing.

Contract (see docs/webapp.md):

STAGES: dict[str, dict]
    id -> {"title": str, "size_gb": float, "install": list[str]}   # install = argv, cwd = repo root

PIPELINES: list[dict]
    {"id", "title", "description", "stage",
     "inputs":  [{"name", "type": "video"|"image"|"images", "required": bool, "label"}],
     "options": [{"name", "type": "bool"|"int"|"float"|"text", "default", "label", "choices"?}],
     "picker":  "point"|"mask"|"none",
     "outputs": [{"name", "type": "video"|"image"}]}

job = {"id": str, "dir": "/workspace/jobs/video/<id>",
       "inputs": {name: path | [paths]}, "params": {name: value}}

installed(stage_id) -> bool
prep(pipeline_id, job) -> argv | None
run(pipeline_id, job, points, mask_path) -> argv
outputs(pipeline_id, job) -> [names relative to job["dir"] that exist]
pick_frame(pipeline_id, job) -> name relative to job["dir"] | None
"""
import json
import os
import shutil
from pathlib import Path

WS = Path(os.environ.get("WORKSPACE", "/workspace"))
REPO = Path(__file__).resolve().parent.parent
MODELS = WS / "models"
VENVS = WS / "venvs"

# ---------------------------------------------------------------------------
# Stages (install commands run by the panel; cwd = repo root)
# ---------------------------------------------------------------------------

STAGES: dict[str, dict] = {
    "face": {
        "title": "Только лицо (FaceFusion)",
        "size_gb": 3,
        "install": ["bash", "bin/setup.sh", "--face-only"],
    },
    "photo": {
        "title": "Раздеть фото (SDXL inpaint)",
        "size_gb": 30,
        "install": ["bash", "bin/setup.sh", "--undress-only"],
    },
    "video": {
        "title": "Раздеть в видео (Wan Animate)",
        "size_gb": 50,
        "install": ["bash", "bin/setup.sh", "--animate-only"],
    },
    "t2v": {
        "title": "Текст → видео (Wan 2.2 T2V)",
        "size_gb": 67,
        "install": ["bash", "bin/setup.sh", "--stage", "t2v"],
    },
}

# ---------------------------------------------------------------------------
# Pipelines
# ---------------------------------------------------------------------------

PIPELINES: list[dict] = [
    {
        "id": "face_swap",
        "title": "Только лицо",
        "description": "Заменить лицо в ролике. Тело, одежда, фон и повороты головы остаются "
                       "из оригинала, звук сохраняется.",
        "stage": "face",
        "inputs": [
            {"name": "clip", "type": "video", "required": True, "label": "Видео"},
            {"name": "sources", "type": "images", "required": True, "label": "Фото лица (1–3)"},
        ],
        "options": [
            {"name": "hq", "type": "bool", "default": True, "label": "Высокое качество"},
            {"name": "max_seconds", "type": "int", "default": 0,
             "label": "Секунд (0 = весь ролик)"},
            {"name": "start", "type": "int", "default": 0, "label": "Начать с секунды"},
            {"name": "selector", "type": "text", "default": "reference", "label": "Режим лиц",
             "choices": ["reference", "one", "many"]},
            {"name": "model", "type": "text", "default": "hyperswap_1a_256", "label": "Модель свопа",
             "choices": ["hyperswap_1a_256", "hyperswap_1b_256", "hyperswap_1c_256",
                         "inswapper_128", "inswapper_128_fp16", "uniface_256",
                         "simswap_256", "ghost_3_256"]},
            {"name": "swapper_weight", "type": "float", "default": 1.0,
             "label": "Сила свопа (0–1, больше = ближе к источнику)"},
            {"name": "enhancer", "type": "text", "default": "gpen_bfr_512", "label": "Улучшайзер",
             "choices": ["gpen_bfr_512", "gpen_bfr_256", "gfpgan_1.4", "codeformer", "none"]},
            {"name": "enhancer_blend", "type": "int", "default": 80, "label": "Blend улучшайзера"},
            {"name": "mask_types", "type": "text", "default": "box occlusion", "label": "Маска лица",
             "choices": ["box occlusion", "box occlusion region", "box"]},
        ],
        "picker": "point",
        "outputs": [
            {"name": "face_out.mp4", "type": "video"},
            {"name": "face_compare.mp4", "type": "video"},
            {"name": "face_check.png", "type": "image"},
            {"name": "face_sheet.jpg", "type": "image"},
        ],
    },
    {
        "id": "photo_undress",
        "title": "Раздеть фото",
        "description": "Закрасить одежду и перерисовать её в кожу. Лицо, поза и фон остаются "
                       "из исходного фото. Результат — референс для «Раздеть в видео».",
        "stage": "photo",
        "inputs": [
            {"name": "photo", "type": "image", "required": True, "label": "Фото в полный рост"},
        ],
        "options": [
            {"name": "auto_mask", "type": "bool", "default": True,
             "label": "Авто-маска одежды (Segformer)"},
            {"name": "auto_prompt", "type": "bool", "default": True,
             "label": "Авто-промпт по фото (Qwen2.5-VL)"},
            {"name": "controlnet", "type": "bool", "default": True,
             "label": "ControlNet позы (сохранять положение тела)"},
            {"name": "long_side", "type": "int", "default": 1280, "label": "Разрешение, длинная сторона"},
            {"name": "dilate", "type": "int", "default": 12, "label": "Расширить авто-маску, px"},
            {"name": "skin_match", "type": "bool", "default": True,
             "label": "Подгонять цвет кожи тела под лицо"},
            {"name": "count", "type": "int", "default": 4, "label": "Вариантов"},
            {"name": "seed", "type": "int", "default": 42, "label": "Seed"},
            {"name": "steps", "type": "int", "default": 30, "label": "Шаги"},
            {"name": "cfg", "type": "float", "default": 7.0, "label": "CFG"},
            {"name": "grow", "type": "int", "default": 6, "label": "Расширить маску в inpaint, px"},
            {"name": "prompt", "type": "text", "default": "",
             "label": "Промпт (пусто = авто/стандартный)"},
        ],
        "picker": "mask",
        "outputs": [
            {"name": "undressed.png", "type": "image"},
            {"name": "undress", "type": "image"},
        ],
    },
    {
        "id": "video_undress",
        "title": "Раздеть в видео",
        "description": "Вставить тело с раздетого референса в ролик. Движения, камера, фон и "
                       "звук — из оригинала.",
        "stage": "video",
        "inputs": [
            {"name": "clip", "type": "video", "required": True, "label": "Видео"},
            {"name": "ref", "type": "image", "required": True, "label": "Раздетый референс"},
        ],
        "options": [
            {"name": "max_seconds", "type": "int", "default": 5, "label": "Секунд"},
            {"name": "start", "type": "int", "default": 0, "label": "Начать с секунды"},
            {"name": "hq", "type": "bool", "default": True, "label": "720p (медленнее)"},
            {"name": "seed", "type": "int", "default": 42, "label": "Seed"},
            {"name": "steps", "type": "int", "default": 6, "label": "Шаги"},
            {"name": "relight", "type": "float", "default": 1.0, "label": "Подгонка света"},
            {"name": "lora", "type": "text", "default": "",
             "label": "LoRA лица (имя из models/loras, пусто = без LoRA)"},
            {"name": "identity", "type": "float", "default": 0.0,
             "label": "Сила LoRA лица (0 = выкл., работает только с именем LoRA)"},
        ],
        "picker": "point",
        "outputs": [
            {"name": "out.mp4", "type": "video"},
            {"name": "compare.mp4", "type": "video"},
            {"name": "check_mask.png", "type": "image"},
            {"name": "check_pose.png", "type": "image"},
            {"name": "check_face.png", "type": "image"},
            {"name": "ref.png", "type": "image"},
        ],
    },
    {
        "id": "t2v",
        "title": "Текст → видео",
        "description": "Сгенерировать ролик по промпту (Wan 2.2 T2V, один кусок ~5 с, без звука). "
                       "Для откровенных сцен нужен NSFW-LoRA — укажи его имя.",
        "stage": "t2v",
        "inputs": [],
        "options": [
            {"name": "prompt", "type": "text", "default": "", "label": "Промпт (английский)"},
            {"name": "seconds", "type": "int", "default": 5, "label": "Секунд (макс. 5)"},
            {"name": "hq", "type": "bool", "default": False, "label": "720p (медленнее)"},
            {"name": "seed", "type": "int", "default": 42, "label": "Seed"},
            {"name": "negative", "type": "text", "default": "",
             "label": "Негатив (пусто = стандартный)"},
            {"name": "lora", "type": "text", "default": "",
             "label": "LoRA (имя из models/loras, пусто = без)"},
            {"name": "lora_strength", "type": "float", "default": 1.0, "label": "Сила LoRA"},
        ],
        "picker": "none",
        "outputs": [{"name": "out.mp4", "type": "video"}],
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _have(*paths: Path) -> bool:
    return all(p.exists() for p in paths)


def _link_input(src: str, job_dir: Path, base: str) -> Path:
    """Hardlink (or copy) an uploaded file to the name the shell script expects."""
    src_path = Path(src)
    dst = job_dir / f"{base}{src_path.suffix.lower()}"
    for old in job_dir.glob(f"{base}.*"):
        if old.is_file() or old.is_symlink():
            old.unlink()
    try:
        os.link(src_path, dst)
    except OSError:
        shutil.copy2(src_path, dst)
    return dst


# ---------------------------------------------------------------------------
# Contract
# ---------------------------------------------------------------------------


YUNET = MODELS / "detection" / "face_detection_yunet_2023mar.onnx"


def installed(stage_id: str) -> bool:
    if stage_id == "face":
        models = WS / "facefusion" / ".assets" / "models"
        return (_have(VENVS / "facefusion" / "bin" / "python", YUNET)
                and models.is_dir() and any(models.iterdir()))
    if stage_id == "t2v":
        return _have(
            VENVS / "comfyui" / "bin" / "python",
            MODELS / "diffusion_models" / "wan2.2_t2v_high_noise_14B_fp16.safetensors",
            MODELS / "diffusion_models" / "wan2.2_t2v_low_noise_14B_fp16.safetensors",
            MODELS / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
            MODELS / "vae" / "wan_2.1_vae.safetensors",
            MODELS / "loras" / "wan2.2_t2v_lightx2v_4steps_lora_v1.1_high_noise.safetensors",
            MODELS / "loras" / "wan2.2_t2v_lightx2v_4steps_lora_v1.1_low_noise.safetensors",
        )
    if stage_id in ("photo", "video"):
        common = _have(
            VENVS / "comfyui" / "bin" / "python",
            MODELS / "checkpoints" / "juggernautXL_v9.safetensors",
            MODELS / "controlnet" / "openpose_sdxl.safetensors",
            MODELS / "hf" / "segformer_clothes" / "model.safetensors",
            MODELS / "hf" / "qwen25vl3b" / "config.json",
        )
        if stage_id == "photo":
            return common
        return common and _have(
            MODELS / "diffusion_models" / "wan2.2_animate_14B_int8_convrot.safetensors",
            MODELS / "text_encoders" / "umt5_xxl_fp8_e4m3fn_scaled.safetensors",
            MODELS / "vae" / "wan_2.1_vae.safetensors",
            MODELS / "clip_vision" / "clip_vision_h.safetensors",
            MODELS / "detection" / "yolov10m.onnx",
            MODELS / "sam2" / "sam2.1_hiera_base_plus.safetensors",
        )
    return False


def prep(pipeline_id: str, job: dict) -> list[str] | None:
    job_dir = Path(job["dir"])
    params = job["params"]

    if pipeline_id == "t2v":
        return None  # no inputs, nothing to prepare

    if pipeline_id == "face_swap":
        # Trim once, sample frames and detect faces into face_sheet.jpg + faces.json.
        argv = [str(VENVS / "facefusion" / "bin" / "python"), "bin/face_sheet.py",
                "--video", job["inputs"]["clip"], "--out-dir", job["dir"],
                "--model", str(YUNET),
                "--count", "9",
                "--start", str(max(0, int(params.get("start", 0)))),
                "--max-seconds", str(max(0, int(params.get("max_seconds", 0)))),
                "--sources", *job["inputs"].get("sources", [])]
        return argv

    if pipeline_id == "photo_undress":
        _link_input(job["inputs"]["photo"], job_dir, "photo")
        argv = ["bash", "bin/undress.sh", job["id"], "--prep"]
        if params.get("auto_mask", True):
            argv += ["--auto-mask", "--dilate", str(max(0, int(params.get("dilate", 12))))]
        return argv

    if pipeline_id == "video_undress":
        _link_input(job["inputs"]["clip"], job_dir, "clip")
        argv = ["bash", "bin/make_video.sh", job["id"], "--prep",
                "--max-seconds", str(max(1, int(params.get("max_seconds", 5))))]
        if int(params.get("start", 0)) > 0:
            argv += ["--start", str(int(params["start"]))]
        if params.get("hq"):
            argv += ["--hq"]
        return argv

    raise ValueError(f"unknown pipeline: {pipeline_id}")


def _pick_face(job_dir: Path, points: list[dict]) -> tuple[int, int, str]:
    """Map the clicked point on the contact sheet to (frame index, face position, target video)."""
    data = json.loads((job_dir / "faces.json").read_text(encoding="utf-8"))
    candidates = []
    for frame in data.get("frames", []):
        for face in frame.get("faces", []):
            x, y, w, h = face["sheet_box"]
            candidates.append((x + w / 2, y + h / 2, frame["index"], face["pos"]))
    if not candidates:
        raise ValueError("на кадрах не найдено ни одного лица")
    positives = [p for p in points if not p.get("neg")]
    if positives:
        px, py = float(positives[0]["x"]), float(positives[0]["y"])
        best = min(candidates, key=lambda c: (c[0] - px) ** 2 + (c[1] - py) ** 2)
    else:
        best = candidates[0]
    return best[2], best[3], data["target"]


def run(pipeline_id: str, job: dict, points: list[dict], mask_path: str | None) -> list[str]:
    params = job["params"]

    if pipeline_id == "t2v":
        prompt = str(params.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("введите промпт (лучше по-английски)")
        argv = ["bash", "bin/make_t2v.sh", job["id"], "--prompt", prompt,
                "--seconds", str(max(1, min(5, int(params.get("seconds", 5))))),
                "--seed", str(int(params.get("seed", 42)))]
        if params.get("hq"):
            argv += ["--hq"]
        negative = str(params.get("negative") or "").strip()
        if negative:
            argv += ["--negative", negative]
        lora = str(params.get("lora") or "").strip()
        if lora:
            argv += ["--lora", lora, "--lora-strength", str(float(params.get("lora_strength", 1.0)))]
        return argv

    if pipeline_id == "face_swap":
        sources = job["inputs"].get("sources") or []
        if not sources:
            raise ValueError("загрузите хотя бы одно фото лица")
        frame_index, face_pos, target = _pick_face(Path(job["dir"]), points)
        argv = ["bash", "bin/face_swap.sh", job["id"],
                "--target", target,
                "--source", *sources,
                "--selector", str(params.get("selector", "reference")),
                "--face-position", str(face_pos),
                "--reference-frame", str(frame_index),
                "--model", str(params.get("model", "hyperswap_1a_256")),
                "--weight", str(float(params.get("swapper_weight", 1.0))),
                "--enhancer", str(params.get("enhancer", "gpen_bfr_512")),
                "--blend", str(int(params.get("enhancer_blend", 80))),
                "--mask-types", str(params.get("mask_types", "box occlusion"))]
        if params.get("hq"):
            argv += ["--hq"]
        return argv

    if pipeline_id == "photo_undress":
        argv = ["bash", "bin/undress.sh", job["id"],
                "--count", str(max(1, int(params.get("count", 4)))),
                "--seed", str(int(params.get("seed", 42))),
                "--steps", str(max(1, int(params.get("steps", 30)))),
                "--cfg", str(float(params.get("cfg", 7.0))),
                "--grow", str(max(0, int(params.get("grow", 6)))),
                "--long-side", str(max(512, int(params.get("long_side", 1280))))]
        if params.get("auto_mask", True):
            argv += ["--auto-mask", "--dilate", str(max(0, int(params.get("dilate", 12))))]
        if params.get("auto_prompt", True):
            argv += ["--auto-prompt"]
        if params.get("controlnet", True):
            argv += ["--controlnet-strength", str(float(params.get("controlnet_strength", 0.7)))]
        else:
            argv += ["--no-controlnet"]
        if not params.get("skin_match", True):
            argv += ["--no-skin-match"]
        prompt = str(params.get("prompt") or "").strip()
        if prompt:
            argv += ["--prompt", prompt]
        return argv

    if pipeline_id == "video_undress":
        positive = [f'{int(p["x"])},{int(p["y"])}' for p in points if not p.get("neg")]
        negative = [f'{int(p["x"])},{int(p["y"])}' for p in points if p.get("neg")]
        if not positive:
            raise ValueError("поставьте хотя бы одну точку на человеке (клик по кадру)")
        argv = ["bash", "bin/make_video.sh", job["id"]]
        for point in positive:
            argv += ["--point", point]
        for point in negative:
            argv += ["--not", point]
        argv += ["--ref", job["inputs"]["ref"],
                 "--seed", str(int(params.get("seed", 42))),
                 "--steps", str(max(1, int(params.get("steps", 6)))),
                 "--relight", str(float(params.get("relight", 1.0)))]
        lora = str(params.get("lora") or "").strip()
        if lora:
            argv += ["--lora", lora]
            identity = float(params.get("identity", 0.0))
            if identity > 0:
                argv += ["--identity", str(identity)]
        return argv

    raise ValueError(f"unknown pipeline: {pipeline_id}")


def outputs(pipeline_id: str, job: dict) -> list[str]:
    job_dir = Path(job["dir"])
    names = {
        "face_swap": ["face_out.mp4", "face_compare.mp4", "face_check.png", "face_sheet.jpg"],
        "photo_undress": ["undressed.png", "undress"],
        "video_undress": ["out.mp4", "compare.mp4", "check_mask.png", "check_pose.png",
                          "check_face.png", "ref.png"],
        "t2v": ["out.mp4"],
    }.get(pipeline_id, [])
    return [name for name in names if (job_dir / name).exists()]


def pick_frame(pipeline_id: str, job: dict) -> str | None:
    job_dir = Path(job["dir"])
    if pipeline_id == "face_swap":
        if (job_dir / "face_sheet.jpg").is_file():
            return "face_sheet.jpg"
    if pipeline_id == "photo_undress":
        for path in sorted(job_dir.glob("photo.*")):
            return path.name
    if pipeline_id == "video_undress":
        if (job_dir / "frame0.jpg").is_file():
            return "frame0.jpg"
    return None
