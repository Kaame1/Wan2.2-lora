# Web app spec — generic media job runner (for Claude)

> **How to use this file.** Give this file to Claude and say:
> «Read this spec, create a folder `webapp-build/` and build everything inside it. Do not touch
> any other files. When done, give me the folder.»
> Another engineer (opencode) will then write `bin/webapp_pipelines.py` and connect the real
> pipelines. Your job is the **generic app only**.

## 1. Goal

A small self-hosted web app that runs **on a RunPod GPU pod** and lets one user run heavy
media-processing jobs from a browser: pick a pipeline, install its dependencies, upload files,
prepare, run, watch progress, and download results.

Typical pipelines this panel is used for: text-to-video and image-to-video generation with
Wan 2.2, LoRA training on a dataset, upscaling, frame interpolation, and similar batch media
work. The app is a **generic job runner**: it does not know what a pipeline does. All pipeline
definitions and commands live in `bin/webapp_pipelines.py`, written by another engineer.

## 2. Hard rules

- **Do not** implement any image/video processing, prompts, models, or pipeline logic.
- **Do not** modify existing `bin/*.sh`, `config/*`, `docs/*`.
- **Do not** hardcode scenarios. Everything comes from `webapp_pipelines.STAGES/PIPELINES`.
- Work only inside a new folder `webapp-build/` at the repo root, mirroring repo paths:
  ```
  webapp-build/
  ├── bin/
  │   ├── webapp.sh
  │   ├── webapp.py
  │   └── webapp_pipelines.py      # STUB only (interface + empty data)
  ├── web/
  │   ├── index.html
  │   ├── app.js
  │   └── style.css
  └── README-webapp.md
  ```
- The app must work with an **empty** `webapp_pipelines.py` (show “нет сценариев”).
- No external CDNs, no telemetry, no npm/React/Vite. Plain HTML/CSS/JS, no build step.

## 3. Environment

- Ubuntu, Python 3.12. `uv` at `/workspace/.local/bin/uv` (add to PATH if missing).
- Repo root: `/workspace/Wan2.2-lora` (when integrated, `bin/webapp.py` sits in `bin/`).
- Run commands with `cwd = repo root` and `env WORKSPACE=/workspace`.
- GPU jobs must run **one at a time** (simple in-process queue).
- Server binds `0.0.0.0`, port from `WEB_PORT` (default `8000`).
- Runs in the foreground inside `tmux`; must survive a browser refresh (state on disk).

## 4. Stack

- Python 3.12, **FastAPI**, **uvicorn**, **python-multipart**.
- Storage: SQLite (stdlib `sqlite3`) or a JSON index — your choice, keep it simple.
- Frontend: vanilla HTML/CSS/JS, no build step.
- Only stdlib + the three packages above. No other dependencies.

## 5. Contract with `bin/webapp_pipelines.py` (exact)

The app imports it as `import webapp_pipelines` (same directory as `webapp.py`).

```python
STAGES: dict[str, dict] = {}
# id -> {
#   "title": str,
#   "size_gb": float,
#   "install": list[str],          # argv, e.g. ["bash","bin/setup.sh","--stage","photo"]
# }

PIPELINES: list[dict] = []
# {
#   "id": str,
#   "title": str,
#   "description": str,
#   "stage": str,                  # stage id that must be installed first
#   "inputs": [
#     {"name": str, "type": "video"|"image"|"images", "required": bool, "label": str}
#   ],
#   "options": [
#     {"name": str, "type": "bool"|"int"|"float"|"text", "default": any, "label": str}
#   ],
#   "picker": "point"|"mask"|"none",
#   "outputs": [{"name": str, "type": "video"|"image"}],
# }

def installed(stage_id: str) -> bool: ...
def prep(pipeline_id: str, job: dict) -> list[str] | None: ...
def run(pipeline_id: str, job: dict, points: list[dict], mask_path: str | None) -> list[str]: ...
def outputs(pipeline_id: str, job: dict) -> list[str]: ...
def pick_frame(pipeline_id: str, job: dict) -> str | None: ...
```

- `job` = `{"id": str, "dir": str, "inputs": dict, "params": dict}`.
  - `dir` is the job dir: `/workspace/jobs/video/<id>`.
  - `inputs` maps input name to a path (single file) or a list of paths (`images`).
    Example: `{"clip": ".../inputs/clip.mp4", "frames": [".../inputs/frames/0.jpg", ...]}`.
  - `params` maps option name to value (already cast to the option type).
- `points` = `[{"x": int, "y": int, "neg": bool}]` (image pixels, from the picker; may be empty).
- `mask_path` = absolute path to `mask.png` or `None`.
- `prep()` / `run()` return an **argv list** (e.g. `["bash","bin/some_pipeline.sh","job1",...]`)
  or `None` (nothing to run). The app executes it with `cwd=repo`, `env` inherited + `WORKSPACE`.
- `outputs()` returns **file names relative to `job["dir"]`** that exist.
- `pick_frame()` returns a **file name relative to `job["dir"]`** to show in the picker/mask UI,
  or `None`.
- The module may do small file operations (copy/link uploads to the names the scripts expect)
  inside `prep()`/`run()`. It must not run long work itself.

## 6. Runtime layout

Use the **same job dir as the shell scripts**: `/workspace/jobs/video/<job_id>/`.

```
/workspace/jobs/video/<job_id>/
├── inputs/
│   ├── clip.mp4
│   ├── frames/0.jpg 1.jpg …       # for type "images"
│   ├── ref.png                    # for type "image"
│   └── photo.jpg
├── logs/
│   ├── install.log                # install jobs
│   ├── prep.log
│   └── run.log
├── out/                           # optional: copy final outputs here
├── points.json                    # saved by POST /points
├── mask.png                       # saved by POST /mask
├── app.json                       # app metadata (see §7)
└── …                              # script outputs
```

- Uploads: `video`/`image` → `inputs/<name>.<ext>`; `images` → `inputs/<name>/<index>.<ext>`
  (keep upload order, index from 0).
- `dir` is created by the app on job creation.
- `outputs()` names are resolved against `job["dir"]`.

## 7. Data model

`app.json` per job (and/or a DB row):

```json
{
  "id": "20261213-120000-ab12",
  "kind": "run",                 // "run" | "install"
  "pipeline_id": "upscale_video",// null for install
  "stage": "upscale",            // for install jobs
  "title": "Апскейл видео",
  "state": "created",
  "error": null,
  "params": {},
  "inputs": {},
  "created_at": "2026-12-13T12:00:00Z",
  "started_at": null,
  "finished_at": null
}
```

States: `created → uploading → prepped → running → done | failed | canceled`.
Install jobs: `created → running → done | failed`.

Job id: timestamp + random suffix, filesystem-safe (`20261213-120000-ab12`).

## 8. API

All JSON unless noted. Auth required when `WEB_TOKEN` is set (see §11).

| Method | Path | Body | Response |
|---|---|---|---|
| GET | `/api/state` | — | `{stages:[{id,title,size_gb,installed}], pipelines:[…]}` |
| POST | `/api/stages/{id}/install` | — | `{job_id}` (creates an install job, starts it) |
| GET | `/api/jobs` | — | `[{id,title,state,kind,created_at}]` newest first |
| POST | `/api/jobs` | `{pipeline_id, params}` | `{id}` |
| POST | `/api/jobs/{id}/upload/{name}` | multipart `files` | `{ok, files:[…]}` |
| POST | `/api/jobs/{id}/prep` | — | `{ok, frame_url, picker}` |
| GET | `/api/jobs/{id}/frame` | — | image bytes (from `pick_frame()`) |
| POST | `/api/jobs/{id}/points` | `{points:[{x,y,neg}]}` | `{ok}` |
| POST | `/api/jobs/{id}/mask` | multipart `file` (PNG) | `{ok}` |
| POST | `/api/jobs/{id}/run` | — | `{ok}` (starts run in background) |
| GET | `/api/jobs/{id}/status` | — | `{id,state,error,title}` |
| GET | `/api/jobs/{id}/events` | — | `text/event-stream` of the active log |
| GET | `/api/jobs/{id}/outputs` | — | `[{name,url,type}]` |
| GET | `/api/jobs/{id}/zip` | — | zip of `inputs/` + outputs |
| POST | `/api/jobs/{id}/cancel` | — | `{ok}` |
| POST | `/api/terminate` | — | `{ok, message}` |
| GET | `/files/{job_id}/{path:path}` | — | file bytes, **HTTP Range** for video |
| GET | `/login` | — | login page |
| POST | `/login` | form `token` | sets cookie, redirect `/` |
| POST | `/logout` | — | clears cookie |

- `POST /api/jobs/{id}/run` returns immediately; the job runs in the background.
- `GET /api/jobs/{id}/events` streams the current phase log (`install.log` / `prep.log` /
  `run.log`) from the beginning, then follows it; ends when the job is terminal and the file
  is fully sent. Send a heartbeat comment every ~15 s.
- `GET /api/jobs/{id}/frame` serves the file returned by `pick_frame()`.
- `GET /files/{job_id}/{path}` must support `Range` for video playback.
- `POST /api/terminate`: if `RUNPOD_API_KEY` and `RUNPOD_POD_ID` are set, call
  `DELETE https://rest.runpod.io/v1/pods/{RUNPOD_POD_ID}` with `Authorization: Bearer <key>`;
  return the result. Otherwise return `{ok:false, message:"Terminate the pod in RunPod"}`.

## 9. UI (Russian labels)

Single page, top navigation. Sections:

1. **Этапы** — cards: title, size, badge «установлено», button «Установить», live log while
   installing. Installed state from `installed()`.
2. **Новое задание** — select pipeline; upload inputs (drag&drop or file input, show file
   names, allow multiple for `images`); option fields by type; button «Подготовить».
   After prep: if `picker=point` show the frame with a point picker; if `picker=mask` show the
   image with a mask painter; then «Запустить».
3. **Задания** — list with state badge, click opens the job page.
4. **Job page** — title, state, progress bar (indeterminate is fine), live log (SSE),
   outputs (video player / image gallery), «Скачать всё» (zip), «Отмена».
5. **Header** — GPU name, free disk on `/workspace`, «Terminate pod».

Point picker (generic, for pipelines that need coordinates):
- show the frame image;
- click = green dot (positive), Shift+click = red dot (negative);
- «Очистить», «Готово»;
- coordinates in **image pixels** (scale by `naturalWidth / clientWidth`).

Mask painter (generic, for pipelines that need a mask):
- show the image; brush size slider; eraser toggle; «Очистить»;
- export PNG at **natural resolution**, black background, white strokes;
- «Сохранить маску» uploads it.

Empty states: «Нет сценариев» / «Нет заданий». Mobile-readable.

## 10. Process management

- Run commands with `subprocess.Popen(argv, cwd=repo, env=..., stdout=log, stderr=STDOUT,
  start_new_session=True)`.
- One worker thread consumes a queue; only one job runs at a time (install or run).
- Cancel: `os.killpg(os.getpgid(pid), SIGTERM)`, then `SIGKILL` after 10 s; state `canceled`.
- On non-zero exit: state `failed`, store the last ~50 log lines in `error`.
- After a run job succeeds: call `outputs()` and expose them.
- On startup: mark jobs stuck in `running`/`prepped` as `failed` (“server restarted”).

## 11. Auth

- `WEB_TOKEN` env. If set: `/login` form; on success set an `HttpOnly` cookie `web_token`
  (value = token, `SameSite=Lax`); all `/api/*` and `/files/*` require it; `/login` and static
  assets are public.
- If `WEB_TOKEN` is empty: no auth.
- Do not log the token.

## 12. Files and downloads

- Uploads: stream `UploadFile` to disk in chunks (do not read whole file into memory). No size
  limit.
- Video: `Range` requests must work (Starlette `FileResponse` supports it in recent versions —
  verify; otherwise implement 206 manually).
- `zip`: use `zipfile`, stream the archive, include `inputs/` and output files.

## 13. `bin/webapp.sh`

```bash
#!/usr/bin/env bash
set -euo pipefail
WS="${WORKSPACE:-/workspace}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$WS/.local/bin:$PATH"
VENV="$WS/venvs/web"
if [[ ! -x "$VENV/bin/python" ]]; then
  uv venv --quiet --python 3.12 "$VENV"
  uv pip install --quiet --python "$VENV/bin/python" fastapi uvicorn python-multipart
fi
cd "$REPO"
exec "$VENV/bin/python" -m uvicorn webapp:app --app-dir bin --host 0.0.0.0 --port "${WEB_PORT:-8000}"
```

Print (before exec) a hint: expose HTTP port 8000 on RunPod and open the proxy URL.

## 14. `bin/webapp.py` requirements

- `app = FastAPI()`.
- Static: mount `web/` at `/static`, `GET /` returns `web/index.html`.
- Repo root = `Path(__file__).resolve().parent.parent`.
- Job base = `Path(os.environ.get("WORKSPACE","/workspace"))/"jobs"/"video"`.
- Import `webapp_pipelines`; do not reload it per request.
- Validate `pipeline_id`, input names, option types against `PIPELINES`.
- Cast option values to their type; reject unknown options.
- Never trust client paths: resolve inside `job["dir"]` and check it stays inside.
- `POST /api/jobs` creates `dir`, `inputs/`, `logs/`, `app.json`.
- `POST /api/jobs/{id}/prep`: call `prep()`; if not None run and wait; then `pick_frame()`.
- `POST /api/jobs/{id}/run`: read `points.json`/`mask.png` if present, call `run()`, run in
  background, then `outputs()`.
- `POST /api/stages/{id}/install`: create install job, run `STAGES[id]["install"]`, stream to
  `logs/install.log`.
- Serve `web/index.html` at `/`.

## 15. Stub to create as `bin/webapp_pipelines.py`

```python
"""Pipeline adapter. Filled in by the integrator; keep the interface stable."""

STAGES: dict[str, dict] = {}
PIPELINES: list[dict] = []


def installed(stage_id: str) -> bool:
    return False


def prep(pipeline_id: str, job: dict) -> list[str] | None:
    return None


def run(pipeline_id: str, job: dict, points: list[dict], mask_path: str | None) -> list[str]:
    raise NotImplementedError(pipeline_id)


def outputs(pipeline_id: str, job: dict) -> list[str]:
    return []


def pick_frame(pipeline_id: str, job: dict) -> str | None:
    return None
```

### Example pipeline entries (illustrative only — the integrator writes the real ones)

```python
STAGES = {
    "upscale": {"title": "Апскейл", "size_gb": 2, "install": ["bash", "bin/setup.sh", "--stage", "upscale"]},
}

PIPELINES = [
    {
        "id": "upscale_video",
        "title": "Апскейл видео",
        "description": "Увеличить разрешение ролика.",
        "stage": "upscale",
        "inputs": [{"name": "clip", "type": "video", "required": True, "label": "Видео"}],
        "options": [{"name": "scale", "type": "int", "default": 2, "label": "Масштаб"}],
        "picker": "none",
        "outputs": [{"name": "out.mp4", "type": "video"}],
    },
    {
        "id": "interpolate",
        "title": "Интерполяция кадров",
        "description": "Повысить FPS.",
        "stage": "interpolate",
        "inputs": [{"name": "clip", "type": "video", "required": True, "label": "Видео"}],
        "options": [{"name": "fps", "type": "int", "default": 60, "label": "FPS"}],
        "picker": "none",
        "outputs": [{"name": "out.mp4", "type": "video"}],
    },
]
```

## 16. Acceptance checklist

- [ ] `bash bin/webapp.sh` starts on `0.0.0.0:8000` and prints the URL hint.
- [ ] `/api/state` returns empty stages/pipelines without errors.
- [ ] With a filled `webapp_pipelines.py` (the integrator will add it): install a stage, see
      the log live, badge turns «установлено».
- [ ] Create a job, upload a video + images, «Подготовить», pick points, «Запустить», see
      progress, play the result, download the zip.
- [ ] Mask pipeline: paint, save, run, see result.
- [ ] Cancel stops the process.
- [ ] Refresh the page keeps jobs (loaded from disk).
- [ ] Works on a phone-width screen.
- [ ] No pipeline-specific names or logic in the app code — only in `webapp_pipelines.py`.

## 17. Handoff

When done, commit the `webapp-build/` folder (or zip it) and give it back. The integrator will:
- copy `webapp-build/bin/*` → `bin/`,
- copy `webapp-build/web/*` → `web/`,
- replace the stub `webapp_pipelines.py` with the real one,
- add the README section and test on a pod.

Do **not** rename files or change the contract signatures.
