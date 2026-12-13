"""Generic media job runner (FastAPI backend).

The app does not know what a pipeline does. Stages, pipelines and the commands to run
all come from ``webapp_pipelines.py`` (same directory). See README-webapp.md.

Run:  uvicorn webapp:app --app-dir bin --host 0.0.0.0 --port 8000   (see bin/webapp.sh)
"""

from __future__ import annotations

import asyncio
import codecs
import hmac
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from html import escape
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

BIN_DIR = Path(__file__).resolve().parent
if str(BIN_DIR) not in sys.path:
    sys.path.insert(0, str(BIN_DIR))

import webapp_pipelines as wp  # noqa: E402  (imported once, never reloaded)

try:
    from python_multipart.multipart import MultipartParser, parse_options_header
except ImportError:  # python-multipart < 0.0.13
    from multipart.multipart import MultipartParser, parse_options_header  # type: ignore

log = logging.getLogger("uvicorn.error")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

REPO = BIN_DIR.parent
WEB_DIR = REPO / "web"
WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
JOBS_BASE = WORKSPACE / "jobs" / "video"
WEB_TOKEN = os.environ.get("WEB_TOKEN", "")
AUTH_COOKIE = "web_token"

ACTIVE_STATES = frozenset({"preparing", "queued", "running"})
TERMINAL_STATES = frozenset({"done", "failed", "canceled"})
# A run job may be (re)started from these states once prep has succeeded.
RUNNABLE_STATES = frozenset({"prepped", "done", "failed", "canceled"})

ERROR_TAIL_LINES = 50
KILL_GRACE_SEC = 10
SSE_POLL_SEC = 0.4
SSE_HEARTBEAT_SEC = 15
SSE_BACKLOG_BYTES = 2 * 1024 * 1024  # on reconnect, send at most this much of an old log
CHUNK = 1024 * 1024

JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
INPUT_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")
EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

INPUT_TYPES = frozenset({"video", "image", "images"})
OPTION_TYPES = frozenset({"bool", "int", "float", "text"})
PICKERS = frozenset({"point", "mask", "none"})
VIDEO_EXT = frozenset({"mp4", "m4v", "mov", "webm", "mkv", "avi", "gif"})
IMAGE_EXT = frozenset({"png", "jpg", "jpeg", "webp", "bmp", "tif", "tiff"})
TEXT_EXT = frozenset({".log", ".txt", ".json", ".csv", ".srt", ".yaml", ".yml", ".toml"})

# One lock for all job metadata and the run queue (Runner uses it as its condition lock).
LOCK = threading.RLock()
# Set on SIGINT/SIGTERM so long-lived requests (SSE, prep) end at once instead of
# holding up uvicorn's graceful shutdown.
SHUTTING_DOWN = threading.Event()


# ---------------------------------------------------------------------------
# Pipeline definitions (read once from webapp_pipelines)
# ---------------------------------------------------------------------------


def _load_stages() -> dict[str, dict]:
    stages: dict[str, dict] = {}
    for sid, stage in (getattr(wp, "STAGES", None) or {}).items():
        if isinstance(stage, dict):
            stages[str(sid)] = stage
        else:
            log.warning("webapp_pipelines: stage %r is not a dict, skipped", sid)
    return stages


def _load_pipelines() -> dict[str, dict]:
    result: dict[str, dict] = {}
    for raw in getattr(wp, "PIPELINES", None) or []:
        if not isinstance(raw, dict) or not raw.get("id"):
            log.warning("webapp_pipelines: pipeline without id skipped: %r", raw)
            continue
        p = dict(raw)
        p["id"] = str(p["id"])
        p["title"] = str(p.get("title") or p["id"])
        p["description"] = str(p.get("description") or "")
        p["stage"] = p.get("stage") or None
        p["picker"] = p.get("picker") if p.get("picker") in PICKERS else "none"
        p["outputs"] = [dict(o) for o in (p.get("outputs") or []) if isinstance(o, dict)]
        inputs = []
        for i in p.get("inputs") or []:
            if not isinstance(i, dict) or not INPUT_NAME_RE.fullmatch(str(i.get("name", ""))):
                log.warning("webapp_pipelines: %s: bad input %r skipped", p["id"], i)
                continue
            i = dict(i, name=str(i["name"]))
            if i.get("type") not in INPUT_TYPES:
                log.warning("webapp_pipelines: %s: input %s has unknown type %r", p["id"], i["name"], i.get("type"))
                i["type"] = "image"
            i["required"] = bool(i.get("required", False))
            i.setdefault("label", i["name"])
            inputs.append(i)
        p["inputs"] = inputs
        options = []
        for o in p.get("options") or []:
            if not isinstance(o, dict) or not o.get("name"):
                log.warning("webapp_pipelines: %s: bad option %r skipped", p["id"], o)
                continue
            o = dict(o, name=str(o["name"]))
            o.setdefault("label", o["name"])
            options.append(o)
        p["options"] = options
        if p["id"] in result:
            log.warning("webapp_pipelines: duplicate pipeline id %s", p["id"])
        result[p["id"]] = p
    return result


STAGES = _load_stages()
PIPES = _load_pipelines()


def _argv(value, where: str) -> list[str] | None:
    """Validate a command returned by webapp_pipelines: argv list or None."""
    if value is None:
        return None
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        raise ValueError(f"{where} must return a list of strings or None, got {type(value).__name__}")
    argv = [os.fspath(a) if isinstance(a, os.PathLike) else str(a) for a in value]
    return argv or None


def _installed(stage_id: str) -> bool:
    try:
        return bool(wp.installed(stage_id))
    except Exception:
        log.exception("webapp_pipelines.installed(%r) failed", stage_id)
        return False


# ---------------------------------------------------------------------------
# Option casting
# ---------------------------------------------------------------------------


def _cast_option(opt: dict, value):
    otype = opt.get("type")
    label = opt.get("label") or opt["name"]
    bad = HTTPException(400, f"Параметр «{label}»: неверное значение {value!r} (ожидается {otype})")
    if otype == "bool":
        if isinstance(value, bool):
            out = value
        elif isinstance(value, (int, float)) and value in (0, 1):
            out = bool(value)
        elif isinstance(value, str) and value.strip().lower() in ("1", "true", "yes", "on", "да"):
            out = True
        elif isinstance(value, str) and value.strip().lower() in ("", "0", "false", "no", "off", "нет"):
            out = False
        else:
            raise bad
    elif otype == "int":
        if isinstance(value, bool):
            raise bad
        try:
            if isinstance(value, int):
                out = value
            else:
                f = float(str(value).strip().replace(",", "."))
                if not f.is_integer():
                    raise ValueError
                out = int(f)
        except (TypeError, ValueError, OverflowError):
            raise bad from None
    elif otype == "float":
        if isinstance(value, bool):
            raise bad
        try:
            out = float(value) if isinstance(value, (int, float)) else float(str(value).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise bad from None
        if not math.isfinite(out):
            raise bad
    elif otype == "text":
        if isinstance(value, (dict, list)):
            raise bad
        out = str(value)
    else:  # unknown type in the definition: pass plain JSON scalars through
        if isinstance(value, (dict, list)):
            raise bad
        out = value
    choices = opt.get("choices")
    if isinstance(choices, (list, tuple)) and choices and out not in choices:
        raise HTTPException(400, f"Параметр «{label}»: значение {out!r} не из списка {list(choices)}")
    return out


def _cast_params(pipe: dict, raw) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise HTTPException(400, "params должен быть объектом")
    opts = {o["name"]: o for o in pipe["options"]}
    unknown = sorted(set(raw) - set(opts))
    if unknown:
        raise HTTPException(400, f"Неизвестные параметры: {', '.join(unknown)}")
    params = {}
    for name, opt in opts.items():
        value = raw.get(name)
        if value is None or (value == "" and opt.get("type") in ("int", "float")):
            default = opt.get("default")
            params[name] = _cast_option(opt, default) if default is not None else None
        else:
            params[name] = _cast_option(opt, value)
    return params


# ---------------------------------------------------------------------------
# Job metadata on disk (app.json per job)
# ---------------------------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _new_job_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    suffix = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(4))
    return f"{stamp}-{suffix}"


def _check_id(job_id: str) -> str:
    if not JOB_ID_RE.fullmatch(job_id or ""):
        raise HTTPException(404, "Задание не найдено")
    return job_id


def read_meta(job_id: str) -> dict | None:
    try:
        data = json.loads((JOBS_BASE / job_id / "app.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("cannot read app.json of %s: %s", job_id, exc)
        return None
    if not isinstance(data, dict):
        return None
    data["id"] = job_id  # the directory name is authoritative
    return data


def write_meta(meta: dict) -> None:
    path = JOBS_BASE / meta["id"] / "app.json"
    tmp = path.with_name("app.json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def get_meta(job_id: str) -> dict:
    _check_id(job_id)
    meta = read_meta(job_id)
    if meta is None:
        raise HTTPException(404, "Задание не найдено")
    return meta


def update_meta(job_id: str, **fields) -> dict:
    with LOCK:
        meta = get_meta(job_id)
        meta.update(fields)
        write_meta(meta)
        return meta


def all_metas() -> list[dict]:
    try:
        entries = list(os.scandir(JOBS_BASE))
    except (FileNotFoundError, NotADirectoryError):
        return []
    metas = []
    for entry in entries:
        # Directories created by the shell scripts have no app.json and are ignored.
        if entry.is_dir() and JOB_ID_RE.fullmatch(entry.name):
            meta = read_meta(entry.name)
            if meta is not None:
                metas.append(meta)
    metas.sort(key=lambda m: (m.get("created_at") or "", m["id"]), reverse=True)
    return metas


def _create_job(*, kind: str, title: str, pipeline_id: str | None, stage: str | None, params: dict) -> dict:
    JOBS_BASE.mkdir(parents=True, exist_ok=True)
    for _ in range(50):
        job_id = _new_job_id()
        jdir = JOBS_BASE / job_id
        try:
            jdir.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise HTTPException(500, "Не удалось выбрать id задания")
    (jdir / "inputs").mkdir()
    (jdir / "logs").mkdir()
    meta = {
        "id": job_id,
        "kind": kind,
        "pipeline_id": pipeline_id,
        "stage": stage,
        "title": title,
        "state": "created",
        "error": None,
        "params": params,
        "inputs": {},
        "created_at": _now(),
        "started_at": None,
        "finished_at": None,
    }
    write_meta(meta)
    return meta


def _run_pipeline(meta: dict) -> dict:
    if meta.get("kind") != "run":
        raise HTTPException(400, "Это задание установки, а не запуска сценария")
    pipe = PIPES.get(meta.get("pipeline_id") or "")
    if pipe is None:
        raise HTTPException(400, f"Сценарий {meta.get('pipeline_id')!r} больше не описан в webapp_pipelines.py")
    return pipe


def wp_job(meta: dict) -> dict:
    """The ``job`` dict passed to webapp_pipelines (absolute paths)."""
    jdir = JOBS_BASE / meta["id"]
    inputs = {}
    for name, rel in (meta.get("inputs") or {}).items():
        if isinstance(rel, list):
            inputs[name] = [str(jdir / r) for r in rel]
        elif rel:
            inputs[name] = str(jdir / rel)
    return {"id": meta["id"], "dir": str(jdir), "inputs": inputs, "params": dict(meta.get("params") or {})}


def safe_join(base: Path, rel: str) -> Path:
    """Resolve a client- or module-supplied relative path inside ``base``.

    Rejects absolute paths and ``..``. Symlinks are allowed only if they point inside the job
    dir or inside WORKSPACE (clients cannot create symlinks; only pipeline code can).
    """
    rel = (rel or "").replace("\\", "/")
    pure = PurePosixPath(rel)
    if not rel or "\x00" in rel or pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise HTTPException(404, "Файл не найден")
    path = base.joinpath(*pure.parts)
    real = path.resolve()
    if not (real.is_relative_to(base.resolve()) or real.is_relative_to(WORKSPACE.resolve())):
        raise HTTPException(404, "Файл не найден")
    return path


# ---------------------------------------------------------------------------
# Logs
# ---------------------------------------------------------------------------


def _log_path(job_id: str, phase: str) -> Path:
    return JOBS_BASE / job_id / "logs" / f"{phase}.log"


def _reset_log(job_id: str, phase: str) -> None:
    # Unlink + recreate (new inode) so open SSE readers notice the restart.
    path = _log_path(job_id, phase)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.touch()


def _append_log(job_id: str, phase: str, text: str) -> None:
    try:
        with open(_log_path(job_id, phase), "a", encoding="utf-8") as fh:
            fh.write(text if text.endswith("\n") else text + "\n")
    except OSError:
        log.exception("cannot append to %s log of %s", phase, job_id)


def log_tail(path: Path, lines: int = ERROR_TAIL_LINES, max_bytes: int = 256 * 1024) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - max_bytes))
            data = fh.read()
    except OSError:
        return ""
    out = []
    for line in ANSI_RE.sub("", data.decode("utf-8", "replace")).split("\n"):
        if "\r" in line:  # progress bars: keep the last visible state
            line = next((s for s in reversed(line.split("\r")) if s.strip()), "")
        out.append(line.rstrip())
    while out and not out[-1]:
        out.pop()
    return "\n".join(out[-lines:])


def _fmt_duration(sec: float) -> str:
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m}m{s:02d}s"


# ---------------------------------------------------------------------------
# Runner: one worker thread, one process at a time
# ---------------------------------------------------------------------------


class Task:
    __slots__ = ("job_id", "phase", "argv", "proc", "pgid", "cancel_requested", "done")

    def __init__(self, job_id: str, phase: str, argv: list[str]):
        self.job_id = job_id
        self.phase = phase  # "install" | "prep" | "run" (also the log file name)
        self.argv = argv
        self.proc: subprocess.Popen | None = None
        self.pgid: int | None = None
        self.cancel_requested = False
        self.done = threading.Event()


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    env["WORKSPACE"] = str(WORKSPACE)
    env.setdefault("PYTHONUNBUFFERED", "1")  # live logs from python scripts
    env.pop("WEB_TOKEN", None)  # scripts do not need the panel password
    return env


def _kill_group(task: Task, grace: float = KILL_GRACE_SEC) -> None:
    """SIGTERM the task's process group, SIGKILL it if still alive after ``grace`` seconds."""
    pgid = task.pgid
    if pgid is None:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return

    def escalate() -> None:
        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return  # group is gone
            time.sleep(0.25)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    threading.Thread(target=escalate, name=f"kill-{pgid}", daemon=True).start()


class Runner:
    def __init__(self) -> None:
        self.cv = threading.Condition(LOCK)
        self.pending: list[Task] = []
        self.current: Task | None = None
        self.stopping = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="job-runner", daemon=True)
            self._thread.start()

    def submit(self, task: Task) -> bool:
        with self.cv:
            meta = read_meta(task.job_id)
            if meta is None or meta.get("state") == "canceled":  # canceled before it was queued
                task.done.set()
                return False
            self.pending.append(task)
            self.cv.notify()
            return True

    def queue_position(self, job_id: str) -> int | None:
        with self.cv:
            for i, task in enumerate(self.pending):
                if task.job_id == job_id:
                    return i + 1
        return None

    def cancel(self, job_id: str) -> str | None:
        """Returns "queued", "running" or None (not in the runner)."""
        with self.cv:
            for task in self.pending:
                if task.job_id == job_id:
                    self.pending.remove(task)
                    task.cancel_requested = True
                    task.done.set()
                    return "queued"
            cur = self.current
            if cur is not None and cur.job_id == job_id:
                cur.cancel_requested = True
                _kill_group(cur)  # no-op if the process is not started yet; _execute checks the flag
                return "running"
        return None

    def shutdown(self) -> None:
        # The server is going away: stop the running process so that a restarted server
        # (which marks it "failed: server restarted") does not race with an orphan on the GPU.
        with self.cv:
            self.stopping = True
            cur = self.current
            if cur is not None and cur.pgid is not None:
                log.warning("server stopping: terminating job %s", cur.job_id)
                try:
                    os.killpg(cur.pgid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    pass

    def _loop(self) -> None:
        while True:
            with self.cv:
                while not self.pending:
                    self.cv.wait()
                task = self.pending.pop(0)
                self.current = task
            try:
                self._execute(task)
            except Exception:
                log.exception("job %s (%s) crashed in the runner", task.job_id, task.phase)
                try:
                    update_meta(task.job_id, state="failed", error=traceback.format_exc()[-4000:],
                                finished_at=_now(), pid=None)
                except Exception:
                    pass
            finally:
                with self.cv:
                    self.current = None
                task.done.set()

    def _execute(self, task: Task) -> None:
        job_id = task.job_id
        with LOCK:
            meta = read_meta(job_id)
            if meta is None or task.cancel_requested:
                return
            meta["phase"] = task.phase
            if task.phase == "prep":
                meta["state"] = "preparing"
            else:
                meta.update(state="running", started_at=_now(), finished_at=None)
            write_meta(meta)

        log_path = _log_path(job_id, task.phase)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        rc: int | None = None
        with open(log_path, "ab", buffering=0) as logf:
            logf.write(f"[webapp] {_now()} $ {shlex.join(task.argv)}\n".encode())
            try:
                proc = subprocess.Popen(
                    task.argv,
                    cwd=REPO,
                    env=_child_env(),
                    stdin=subprocess.DEVNULL,
                    stdout=logf,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # own process group -> killpg() on cancel
                )
            except OSError as exc:
                logf.write(f"[webapp] failed to start: {exc}\n".encode())
            else:
                with LOCK:
                    task.proc = proc
                    task.pgid = proc.pid  # == os.getpgid(proc.pid) thanks to start_new_session
                    if task.cancel_requested:
                        _kill_group(task)
                    update_meta(job_id, pid=proc.pid)
                rc = proc.wait()
            took = _fmt_duration(time.monotonic() - started)
            logf.write(f"\n[webapp] {_now()} exit code {rc} after {took}\n".encode())
        self._finish(task, rc, log_path)

    def _finish(self, task: Task, rc: int | None, log_path: Path) -> None:
        job_id = task.job_id
        if task.cancel_requested:
            update_meta(job_id, state="canceled", finished_at=_now(), cancel_requested=False, pid=None)
        elif self.stopping:
            update_meta(job_id, state="failed", error="server restarted", finished_at=_now(), pid=None)
        elif rc == 0:
            if task.phase == "prep":
                _complete_prep(job_id)
            elif task.phase == "run":
                _complete_run(job_id)
            else:
                update_meta(job_id, state="done", finished_at=_now(), pid=None)
        else:
            error = log_tail(log_path) or f"exit code {rc}"
            update_meta(job_id, state="failed", error=error, finished_at=_now(), pid=None)


runner = Runner()


def _complete_prep(job_id: str) -> None:
    meta = get_meta(job_id)
    frame = None
    try:
        rel = wp.pick_frame(meta["pipeline_id"], wp_job(meta))
        if rel:
            path = safe_join(JOBS_BASE / job_id, str(rel))
            if path.is_file():
                frame = str(rel)
            else:
                _append_log(job_id, "prep", f"[webapp] pick_frame() returned {rel!r}, but the file does not exist")
    except HTTPException:
        _append_log(job_id, "prep", "[webapp] pick_frame() returned a path outside the job dir")
    except Exception:
        _append_log(job_id, "prep", "[webapp] pick_frame() failed:\n" + traceback.format_exc())
    with LOCK:
        meta = get_meta(job_id)
        if meta.get("state") != "preparing":  # canceled meanwhile
            return
        meta.update(state="prepped", prepped_at=_now(), frame=frame, pid=None)
        write_meta(meta)


def _output_names(meta: dict) -> list[str]:
    try:
        names = wp.outputs(meta["pipeline_id"], wp_job(meta)) or []
    except Exception:
        log.exception("webapp_pipelines.outputs(%r) failed", meta.get("pipeline_id"))
        names = meta.get("outputs") or []
    return [str(n) for n in names if n]


def _complete_run(job_id: str) -> None:
    names = _output_names(get_meta(job_id))
    with LOCK:
        meta = get_meta(job_id)
        if meta.get("state") not in ("running", "queued"):
            return
        meta.update(state="done", finished_at=_now(), outputs=names, pid=None)
        meta["started_at"] = meta.get("started_at") or meta["finished_at"]
        write_meta(meta)


def recover_jobs() -> None:
    """Startup: nothing can be running yet, so any in-flight job died with the old server.

    "prepped" jobs are kept: nothing was running for them, the user can still press «Запустить».
    """
    with LOCK:
        for meta in all_metas():
            if meta.get("state") in ACTIVE_STATES:
                meta.update(state="failed", error="server restarted", finished_at=_now(),
                            pid=None, cancel_requested=False)
                write_meta(meta)
                log.warning("job %s marked failed (server restarted)", meta["id"])


# ---------------------------------------------------------------------------
# App, auth, static
# ---------------------------------------------------------------------------


def _chain_exit_signals() -> None:
    """Wrap uvicorn's SIGINT/SIGTERM handlers to also set SHUTTING_DOWN (main thread only)."""
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            prev = signal.getsignal(sig)

            def handler(signum, frame, _prev=prev):
                SHUTTING_DOWN.set()
                if callable(_prev):
                    _prev(signum, frame)
                else:  # SIG_DFL / SIG_IGN: restore and re-deliver
                    signal.signal(signum, _prev)
                    signal.raise_signal(signum)

            signal.signal(sig, handler)
        except (ValueError, OSError, TypeError):
            pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        JOBS_BASE.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log.error("cannot create jobs dir %s: %s", JOBS_BASE, exc)
    _chain_exit_signals()
    recover_jobs()
    runner.start()
    log.info("webapp: repo=%s jobs=%s stages=%d pipelines=%d auth=%s",
             REPO, JOBS_BASE, len(STAGES), len(PIPES), "on" if WEB_TOKEN else "off")
    yield
    runner.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _is_authed(request: Request) -> bool:
    if not WEB_TOKEN:
        return True
    expected = WEB_TOKEN.encode()
    cookie = request.cookies.get(AUTH_COOKIE, "")
    if cookie and hmac.compare_digest(cookie.encode(), expected):
        return True
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and hmac.compare_digest(auth[7:].strip().encode(), expected):
        return True
    return False


class AuthAndCacheMiddleware:
    """Pure ASGI middleware (does not interfere with SSE/streaming).

    - With WEB_TOKEN set: /api/* and /files/* need the cookie (or a Bearer header), "/" redirects
      to /login. /login and /static/* stay public.
    - Adds ``Cache-Control: no-cache`` to the page and static assets so updates are picked up.
    """

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        path = scope["path"]
        if WEB_TOKEN and (path == "/" or path.startswith(("/api/", "/files/"))):
            if not _is_authed(Request(scope)):
                if path == "/":
                    resp = RedirectResponse("/login", status_code=303)
                else:
                    resp = JSONResponse({"detail": "Требуется вход"}, status_code=401)
                return await resp(scope, receive, send)
        if path == "/" or path.startswith("/static/"):
            async def send_no_cache(message):
                if message["type"] == "http.response.start":
                    headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"cache-control"]
                    headers.append((b"cache-control", b"no-cache"))
                    message = {**message, "headers": headers}
                await send(message)

            return await self.inner(scope, receive, send_no_cache)
        return await self.inner(scope, receive, send)


app.add_middleware(AuthAndCacheMiddleware)


class _QuietPolling(logging.Filter):
    """Drop successful access-log lines of the endpoints the UI polls every few seconds."""

    POLLED = re.compile(r"^/api/(system|state|jobs|jobs/[^/]+/(status|events|outputs))$")

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5:
            method, path, status = args[1], str(args[2]).split("?", 1)[0], args[4]
            if method == "GET" and status in (200, 304) and self.POLLED.match(path):
                return False
        return True


logging.getLogger("uvicorn.access").addFilter(_QuietPolling())


LOGIN_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Вход</title><link rel="stylesheet" href="/static/style.css"></head>
<body class="login-page">
<form class="login-box" method="post" action="/login">
  <h1>Вход</h1>
  <p class="muted">Введите токен доступа (переменная WEB_TOKEN).</p>
  {error}
  <input type="password" name="token" autocomplete="current-password" placeholder="Токен" required autofocus>
  <button class="btn primary" type="submit">Войти</button>
</form>
</body></html>"""


@app.get("/login", include_in_schema=False)
def login_page(request: Request):
    if not WEB_TOKEN or _is_authed(request):
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(LOGIN_HTML.format(error=""))


@app.post("/login", include_in_schema=False)
async def login(request: Request, token: str = Form("")):
    if not WEB_TOKEN:
        return RedirectResponse("/", status_code=303)
    if not hmac.compare_digest(token.strip().encode(), WEB_TOKEN.encode()):
        await asyncio.sleep(1.0)  # slow down guessing
        error = f'<p class="login-error">{escape("Неверный токен")}</p>'
        return HTMLResponse(LOGIN_HTML.format(error=error), status_code=401)
    resp = RedirectResponse("/", status_code=303)
    https = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"
    resp.set_cookie(AUTH_COOKIE, WEB_TOKEN, httponly=True, samesite="lax", secure=https,
                    max_age=30 * 24 * 3600, path="/")
    return resp


@app.post("/logout", include_in_schema=False)
def logout():
    resp = RedirectResponse("/login" if WEB_TOKEN else "/", status_code=303)
    resp.delete_cookie(AUTH_COOKIE, path="/")
    return resp


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_DIR / "index.html", media_type="text/html")


app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


# ---------------------------------------------------------------------------
# File responses (HTTP Range for video)
# ---------------------------------------------------------------------------

_RANGE_SUPPORTED = hasattr(FileResponse, "_parse_range_header")  # Starlette >= 0.39


def _file_response(request: Request, path: Path, *, download: bool = False, headers: dict | None = None) -> Response:
    media = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    headers = dict(headers or {})
    disposition = "attachment" if download else "inline"
    if _RANGE_SUPPORTED or "range" not in request.headers:
        return FileResponse(path, media_type=media, headers=headers, filename=path.name,
                            content_disposition_type=disposition)
    return _manual_range(request, path, media, headers)


def _manual_range(request: Request, path: Path, media: str, headers: dict) -> Response:
    """Single-range 206 for old Starlette versions without built-in Range support."""
    size = path.stat().st_size
    match = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", request.headers.get("range", ""))
    if not match or (not match[1] and not match[2]):
        return FileResponse(path, media_type=media, headers=headers)
    if match[1]:
        start, end = int(match[1]), int(match[2]) if match[2] else size - 1
    else:
        start, end = max(0, size - int(match[2])), size - 1
    end = min(end, size - 1)
    if start >= size or start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})

    def body():
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = fh.read(min(CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
                yield chunk

    headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes",
                    "Content-Length": str(end - start + 1)})
    return StreamingResponse(body(), status_code=206, media_type=media, headers=headers)


# ---------------------------------------------------------------------------
# API: state, system, stages
# ---------------------------------------------------------------------------


@app.get("/api/state")
def api_state():
    latest_install: dict[str, dict] = {}
    for meta in all_metas():  # newest first
        if meta.get("kind") == "install" and meta.get("stage") and meta["stage"] not in latest_install:
            latest_install[meta["stage"]] = {"id": meta["id"], "state": meta.get("state")}
    stages = [
        {
            "id": sid,
            "title": str(stage.get("title") or sid),
            "size_gb": stage.get("size_gb"),
            "installed": _installed(sid),
            "job": latest_install.get(sid),
        }
        for sid, stage in STAGES.items()
    ]
    return {"stages": stages, "pipelines": list(PIPES.values())}


_gpu_cache: dict = {"t": -1e9, "v": None}


def _num(text: str):
    try:
        return float(text)
    except ValueError:
        return None


def _gpu_info():
    now = time.monotonic()
    if now - _gpu_cache["t"] < 4:
        return _gpu_cache["v"]
    gpus = None
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            out = subprocess.run(
                [exe, "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=5,
            ).stdout
            gpus = []
            for line in out.strip().splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 4:
                    gpus.append({"name": parts[0], "mem_used_mb": _num(parts[1]),
                                 "mem_total_mb": _num(parts[2]), "util": _num(parts[3])})
            gpus = gpus or None
        except (OSError, subprocess.SubprocessError):
            gpus = None
    _gpu_cache.update(t=now, v=gpus)
    return gpus


@app.get("/api/system")
def api_system():
    disk = None
    probe = WORKSPACE
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
        disk = {"path": str(WORKSPACE), "free_gb": round(usage.free / 1e9, 1), "total_gb": round(usage.total / 1e9, 1)}
    except OSError:
        pass
    with LOCK:
        cur = runner.current
        queued = len(runner.pending)
    running = None
    if cur is not None:
        meta = read_meta(cur.job_id) or {}
        running = {"id": cur.job_id, "title": meta.get("title") or cur.job_id, "phase": cur.phase}
    return {
        "gpu": _gpu_info(),
        "disk": disk,
        "running": running,
        "queued": queued,
        "auth": bool(WEB_TOKEN),
        "can_terminate": bool(os.environ.get("RUNPOD_API_KEY") and os.environ.get("RUNPOD_POD_ID")),
    }


@app.post("/api/stages/{stage_id}/install")
def install_stage(stage_id: str):
    stage = STAGES.get(stage_id)
    if stage is None:
        raise HTTPException(404, "Этап не найден")
    try:
        argv = _argv(stage.get("install"), f"STAGES[{stage_id!r}]['install']")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not argv:
        raise HTTPException(400, "У этапа нет команды установки")
    with LOCK:
        for meta in all_metas():
            if meta.get("kind") == "install" and meta.get("stage") == stage_id and meta.get("state") in ACTIVE_STATES:
                return {"job_id": meta["id"], "already": True}
        meta = _create_job(kind="install", title=f"Установка: {stage.get('title') or stage_id}",
                           pipeline_id=None, stage=stage_id, params={})
        meta.update(state="queued", phase="install")
        write_meta(meta)
    runner.submit(Task(meta["id"], "install", argv))
    return {"job_id": meta["id"]}


# ---------------------------------------------------------------------------
# API: jobs
# ---------------------------------------------------------------------------


@app.get("/api/jobs")
def list_jobs():
    return [
        {k: m.get(k) for k in ("id", "title", "state", "kind", "created_at", "pipeline_id", "stage")}
        for m in all_metas()
    ]


@app.post("/api/jobs")
def create_job(body: dict = Body(...)):
    pipeline_id = body.get("pipeline_id")
    pipe = PIPES.get(pipeline_id) if isinstance(pipeline_id, str) else None
    if pipe is None:
        raise HTTPException(400, f"Неизвестный сценарий: {pipeline_id!r}")
    params = _cast_params(pipe, body.get("params"))
    with LOCK:
        meta = _create_job(kind="run", title=pipe["title"], pipeline_id=pipe["id"], stage=pipe.get("stage"),
                           params=params)
    return {"id": meta["id"]}


@app.delete("/api/jobs/{job_id}")
def delete_job(job_id: str):
    with LOCK:
        meta = get_meta(job_id)
        if meta.get("state") in ACTIVE_STATES:
            raise HTTPException(409, "Задание выполняется: сначала отмените его")
        trash = JOBS_BASE / f".deleting-{job_id}-{secrets.token_hex(3)}"
        os.replace(JOBS_BASE / job_id, trash)  # instant; the slow rmtree happens outside the lock
    shutil.rmtree(trash, ignore_errors=True)
    return {"ok": True}


def _frame_url(meta: dict) -> str | None:
    return f"/api/jobs/{quote(meta['id'])}/frame" if meta.get("frame") else None


@app.get("/api/jobs/{job_id}/status")
def job_status(job_id: str):
    meta = get_meta(job_id)
    jdir = JOBS_BASE / job_id
    pipe = PIPES.get(meta.get("pipeline_id") or "")
    inputs = {}
    for name, rel in (meta.get("inputs") or {}).items():
        inputs[name] = [PurePosixPath(r).name for r in rel] if isinstance(rel, list) else [PurePosixPath(rel).name]
    resp = {k: meta.get(k) for k in (
        "id", "state", "error", "title", "kind", "pipeline_id", "stage", "phase", "params",
        "created_at", "started_at", "finished_at", "prepped_at", "cancel_requested",
    )}
    resp.update(
        inputs=inputs,
        picker=pipe["picker"] if pipe else "none",
        frame_url=_frame_url(meta),
        queue_position=runner.queue_position(job_id),
        logs=[p for p in ("install", "prep", "run") if (jdir / "logs" / f"{p}.log").is_file()],
        has_points=(jdir / "points.json").is_file(),
        has_mask=(jdir / "mask.png").is_file(),
    )
    return resp


# --- upload (streamed straight to the job dir, no temp copy, no size limit) ---


def _pick_ext(filename: str, content_type: str) -> str:
    ext = PurePosixPath(filename.replace("\\", "/")).suffix.lower().lstrip(".")
    if EXT_RE.fullmatch(ext):
        return ext
    guessed = (mimetypes.guess_extension((content_type or "").split(";")[0].strip()) or "").lstrip(".").lower()
    return guessed if EXT_RE.fullmatch(guessed) else "bin"


class _PartWriter:
    """python-multipart callbacks that write file parts named ``files`` (or ``file``) to disk."""

    def __init__(self, dest_dir: Path, limit: int | None):
        self.dest_dir = dest_dir
        self.limit = limit
        self.saved: list[str] = []  # file names inside dest_dir, in upload order
        self._field = bytearray()
        self._value = bytearray()
        self._headers: dict[bytes, bytes] = {}
        self._fh = None
        self._tmp: Path | None = None
        self._final: Path | None = None

    def callbacks(self) -> dict:
        return {
            "on_part_begin": self._part_begin,
            "on_header_field": lambda d, s, e: self._field.extend(d[s:e]),
            "on_header_value": lambda d, s, e: self._value.extend(d[s:e]),
            "on_header_end": self._header_end,
            "on_headers_finished": self._headers_finished,
            "on_part_data": self._part_data,
            "on_part_end": self._part_end,
        }

    def _part_begin(self) -> None:
        self._headers = {}

    def _header_end(self) -> None:
        self._headers[bytes(self._field).lower()] = bytes(self._value)
        self._field.clear()
        self._value.clear()

    def _headers_finished(self) -> None:
        _, params = parse_options_header(self._headers.get(b"content-disposition", b""))
        field = params.get(b"name", b"").decode("utf-8", "replace")
        filename = params.get(b"filename")
        if field not in ("files", "file") or filename is None:
            return  # ignore non-file fields
        if self.limit is not None and len(self.saved) >= self.limit:
            return  # single-file input: keep the first file only
        ext = _pick_ext(filename.decode("utf-8", "replace"),
                        self._headers.get(b"content-type", b"").decode("latin-1"))
        self._final = self.dest_dir / f"{len(self.saved)}.{ext}"
        self._tmp = self._final.with_name(self._final.name + ".part")
        self._fh = open(self._tmp, "wb")

    def _part_data(self, data: bytes, start: int, end: int) -> None:
        if self._fh is not None:
            self._fh.write(data[start:end])

    def _part_end(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            os.replace(self._tmp, self._final)
            self.saved.append(self._final.name)

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None


def _image_files(folder: Path) -> list[Path]:
    files = [p for p in folder.iterdir() if p.is_file() and not p.name.endswith(".part")]

    def key(p: Path):
        stem = p.name.split(".", 1)[0]
        return (0, int(stem), "") if stem.isdigit() else (1, 0, p.name)

    return sorted(files, key=key)


def _commit_upload(job_id: str, spec: dict, staging: Path, saved: list[str], append: bool) -> list[str]:
    name = spec["name"]
    inputs_dir = JOBS_BASE / job_id / "inputs"
    with LOCK:
        meta = get_meta(job_id)
        if meta.get("state") in ACTIVE_STATES:
            raise HTTPException(409, "Задание выполняется")
        if spec["type"] == "images":
            target = inputs_dir / name
            start = 0
            if append and target.is_dir():
                nums = [int(p.name.split(".", 1)[0]) for p in _image_files(target) if p.name.split(".", 1)[0].isdigit()]
                start = max(nums) + 1 if nums else 0
            elif target.is_symlink() or target.is_file():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            target.mkdir(exist_ok=True)
            new = []
            for i, fname in enumerate(saved):
                dst = target / f"{start + i}.{fname.split('.', 1)[1]}"
                os.replace(staging / fname, dst)
                new.append(f"inputs/{name}/{dst.name}")
            meta.setdefault("inputs", {})[name] = [f"inputs/{name}/{p.name}" for p in _image_files(target)]
        else:
            for old in inputs_dir.iterdir():
                if old.name.rsplit(".", 1)[0] == name and (old.is_file() or old.is_symlink()):
                    old.unlink()
            dst = inputs_dir / f"{name}.{saved[0].split('.', 1)[1]}"
            os.replace(staging / saved[0], dst)
            new = [f"inputs/{dst.name}"]
            meta.setdefault("inputs", {})[name] = new[0]
        # New inputs invalidate an earlier prep.
        meta.update(state="uploading", prepped_at=None, frame=None, error=None)
        write_meta(meta)
    return new


@app.post("/api/jobs/{job_id}/upload/{name}")
async def upload_input(job_id: str, name: str, request: Request, append: bool = False):
    meta = get_meta(job_id)
    pipe = _run_pipeline(meta)
    spec = next((i for i in pipe["inputs"] if i["name"] == name), None)
    if spec is None:
        raise HTTPException(400, f"У сценария нет входа {name!r}")
    if meta.get("state") in ACTIVE_STATES:
        raise HTTPException(409, "Задание выполняется")
    ctype, opts = parse_options_header(request.headers.get("content-type", ""))
    if ctype != b"multipart/form-data" or not opts.get(b"boundary"):
        raise HTTPException(400, "Ожидается multipart/form-data с полем files")

    staging = JOBS_BASE / job_id / "inputs" / f".upload-{name}-{secrets.token_hex(4)}"
    staging.mkdir(parents=True)
    writer = _PartWriter(staging, limit=None if spec["type"] == "images" else 1)
    parser = MultipartParser(opts[b"boundary"], writer.callbacks())
    try:
        buf = bytearray()
        async for chunk in request.stream():
            buf += chunk
            if len(buf) >= CHUNK:
                data = bytes(buf)
                buf.clear()
                await run_in_threadpool(parser.write, data)  # disk writes off the event loop
        if buf:
            await run_in_threadpool(parser.write, bytes(buf))
        parser.finalize()
        writer.close()
        if not writer.saved:
            raise HTTPException(400, "В запросе нет файлов (поле files)")
        files = await run_in_threadpool(_commit_upload, job_id, spec, staging, writer.saved, append)
    except ClientDisconnect:
        raise HTTPException(400, "Загрузка прервана") from None
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("upload to %s/%s failed", job_id, name)
        raise HTTPException(400, f"Ошибка загрузки: {exc}") from None
    finally:
        writer.close()
        shutil.rmtree(staging, ignore_errors=True)
    return {"ok": True, "files": files}


# --- prep ---


def _start_prep(job_id: str) -> list[str] | None:
    with LOCK:
        meta = get_meta(job_id)
        pipe = _run_pipeline(meta)
        if meta.get("state") in ACTIVE_STATES:
            raise HTTPException(409, "Задание уже выполняется")
        have = meta.get("inputs") or {}
        missing = [i.get("label") or i["name"] for i in pipe["inputs"] if i["required"] and not have.get(i["name"])]
        if missing:
            raise HTTPException(400, "Не загружены обязательные файлы: " + ", ".join(map(str, missing)))
        prev_state = meta.get("state")
        meta.update(state="preparing", phase="prep", error=None, prepped_at=None, frame=None,
                    started_at=None, finished_at=None, cancel_requested=False)
        write_meta(meta)
        _reset_log(job_id, "prep")
    try:
        return _argv(wp.prep(meta["pipeline_id"], wp_job(meta)), "prep()")
    except Exception as exc:
        _append_log(job_id, "prep", "[webapp] webapp_pipelines.prep() failed:\n" + traceback.format_exc())
        with LOCK:
            if (read_meta(job_id) or {}).get("state") == "preparing":
                update_meta(job_id, state=prev_state)
        raise HTTPException(500, f"Ошибка в webapp_pipelines.prep(): {exc!r}") from None


@app.post("/api/jobs/{job_id}/prep")
async def prep_job(job_id: str):
    argv = await run_in_threadpool(_start_prep, job_id)
    if argv is None:
        _append_log(job_id, "prep", "[webapp] prep(): nothing to run")
        await run_in_threadpool(_complete_prep, job_id)
    else:
        task = Task(job_id, "prep", argv)
        runner.submit(task)
        # Waits for the queue + the command. The work continues even if the client goes away.
        while not task.done.is_set() and not SHUTTING_DOWN.is_set():
            await asyncio.sleep(0.25)
    meta = get_meta(job_id)
    pipe = PIPES.get(meta.get("pipeline_id") or "")
    picker = pipe["picker"] if pipe else "none"
    if meta.get("state") == "prepped":
        return {"ok": True, "frame_url": _frame_url(meta), "picker": picker}
    return {"ok": False, "state": meta.get("state"), "error": meta.get("error"), "frame_url": None, "picker": picker}


@app.get("/api/jobs/{job_id}/frame")
def job_frame(job_id: str, request: Request):
    meta = get_meta(job_id)
    _run_pipeline(meta)
    try:
        rel = wp.pick_frame(meta["pipeline_id"], wp_job(meta))
    except Exception:
        log.exception("webapp_pipelines.pick_frame failed")
        rel = None
    rel = rel or meta.get("frame")
    if not rel:
        raise HTTPException(404, "Кадр недоступен")
    path = safe_join(JOBS_BASE / job_id, str(rel))
    if not path.is_file():
        raise HTTPException(404, "Кадр недоступен")
    return _file_response(request, path, headers={"Cache-Control": "no-store"})


# --- picker results ---


def _editable_run_job(job_id: str) -> dict:
    meta = get_meta(job_id)
    _run_pipeline(meta)
    if meta.get("state") in ACTIVE_STATES:
        raise HTTPException(409, "Задание выполняется")
    return meta


@app.post("/api/jobs/{job_id}/points")
def save_points(job_id: str, body: dict = Body(...)):
    _editable_run_job(job_id)
    points = body.get("points")
    if not isinstance(points, list) or len(points) > 10000:
        raise HTTPException(400, "points должен быть списком")
    clean = []
    for p in points:
        try:
            x, y = int(round(float(p["x"]))), int(round(float(p["y"])))
        except (TypeError, KeyError, ValueError, OverflowError):
            raise HTTPException(400, f"Неверная точка: {p!r}") from None
        if x < 0 or y < 0:
            raise HTTPException(400, f"Неверная точка: {p!r}")
        clean.append({"x": x, "y": y, "neg": bool(p.get("neg", False))})
    path = JOBS_BASE / job_id / "points.json"
    tmp = path.with_name("points.json.tmp")
    tmp.write_text(json.dumps(clean), encoding="utf-8")
    os.replace(tmp, path)
    return {"ok": True}


@app.post("/api/jobs/{job_id}/mask")
async def save_mask(job_id: str, file: UploadFile = File(...)):
    _editable_run_job(job_id)
    head = await file.read(8)
    if head != b"\x89PNG\r\n\x1a\n":
        raise HTTPException(400, "Маска должна быть PNG")
    path = JOBS_BASE / job_id / "mask.png"
    tmp = path.with_name("mask.png.part")
    with open(tmp, "wb") as fh:
        fh.write(head)
        while chunk := await file.read(CHUNK):
            fh.write(chunk)
    os.replace(tmp, path)
    return {"ok": True}


# --- run ---


def _read_points(jdir: Path) -> list[dict]:
    try:
        data = json.loads((jdir / "points.json").read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _start_run(job_id: str) -> list[str] | None:
    with LOCK:
        meta = get_meta(job_id)
        _run_pipeline(meta)
        if meta.get("state") in ACTIVE_STATES:
            raise HTTPException(409, "Задание уже выполняется")
        if meta.get("state") not in RUNNABLE_STATES or not meta.get("prepped_at"):
            raise HTTPException(409, "Сначала выполните подготовку («Подготовить»)")
        prev_state, prev_error = meta.get("state"), meta.get("error")
        meta.update(state="queued", phase="run", error=None, started_at=None, finished_at=None,
                    outputs=[], cancel_requested=False)
        write_meta(meta)
        _reset_log(job_id, "run")
    jdir = JOBS_BASE / job_id
    mask = jdir / "mask.png"
    try:
        return _argv(wp.run(meta["pipeline_id"], wp_job(meta), _read_points(jdir),
                            str(mask) if mask.is_file() else None), "run()")
    except Exception as exc:
        _append_log(job_id, "run", "[webapp] webapp_pipelines.run() failed:\n" + traceback.format_exc())
        with LOCK:
            if (read_meta(job_id) or {}).get("state") == "queued":
                update_meta(job_id, state=prev_state, error=prev_error)
        raise HTTPException(500, f"Ошибка в webapp_pipelines.run(): {exc!r}") from None


@app.post("/api/jobs/{job_id}/run")
def run_job(job_id: str):
    argv = _start_run(job_id)
    if argv is None:
        _append_log(job_id, "run", "[webapp] run(): nothing to run")
        _complete_run(job_id)
    else:
        runner.submit(Task(job_id, "run", argv))
    return {"ok": True}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with LOCK:
        meta = get_meta(job_id)
        if meta.get("state") in TERMINAL_STATES:
            return {"ok": False, "message": "Задание уже завершено"}
        where = runner.cancel(job_id)
        phase = meta.get("phase")
        if where == "running":
            meta["cancel_requested"] = True
            write_meta(meta)
            if phase:
                _append_log(job_id, phase, f"\n[webapp] {_now()} cancel requested: SIGTERM, SIGKILL after {KILL_GRACE_SEC}s")
            return {"ok": True, "message": "Останавливаю процесс…"}
        meta.update(state="canceled", finished_at=_now(), cancel_requested=False)
        write_meta(meta)
        if where == "queued" and phase:
            _append_log(job_id, phase, f"[webapp] {_now()} canceled while waiting in the queue")
    return {"ok": True}


# --- live log (SSE) ---


def _sse(event: str, data) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def _event_stream(job_id: str, request: Request):
    phase: str | None = None
    fh = None
    decoder = None
    last_state = None
    last_sent = time.monotonic()
    try:
        yield "retry: 3000\n\n"
        while True:
            meta = read_meta(job_id)
            if meta is None:
                yield _sse("end", {"state": None, "error": "job deleted"})
                return
            state = meta.get("state")
            cur_phase = meta.get("phase") or ""
            if cur_phase != phase:
                if fh is not None:
                    fh.close()
                    fh = None
                phase = cur_phase
                yield _sse("phase", phase)  # client clears its log view
            if phase:
                path = _log_path(job_id, phase)
                if fh is not None:
                    # Log restarted (re-prep / re-run): new inode or shorter file.
                    try:
                        st = os.stat(path)
                        if st.st_ino != os.fstat(fh.fileno()).st_ino or st.st_size < fh.tell():
                            fh.close()
                            fh = None
                            yield _sse("phase", phase)
                    except FileNotFoundError:
                        pass
                if fh is None:
                    try:
                        fh = open(path, "rb")
                    except FileNotFoundError:
                        fh = None
                    else:
                        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                        size = os.fstat(fh.fileno()).st_size
                        if size > SSE_BACKLOG_BYTES:
                            fh.seek(size - SSE_BACKLOG_BYTES)
                            yield _sse("log", f"[… начало лога пропущено ({size // 1024} КБ всего) …]\n")
            if state != last_state:
                last_state = state
                yield _sse("state", {"state": state, "error": meta.get("error"),
                                     "cancel_requested": bool(meta.get("cancel_requested"))})
                last_sent = time.monotonic()
            if fh is not None:
                while chunk := fh.read(65536):
                    text = decoder.decode(chunk)
                    if text:
                        yield _sse("log", text)
                        last_sent = time.monotonic()
            # The state was read before draining the file, so when it is no longer active the
            # process had already finished writing: the log is complete.
            if state not in ACTIVE_STATES:
                if decoder is not None:
                    rest = decoder.decode(b"", final=True)
                    if rest:
                        yield _sse("log", rest)
                yield _sse("end", {"state": state, "error": meta.get("error")})
                return
            if time.monotonic() - last_sent >= SSE_HEARTBEAT_SEC:
                yield ": ping\n\n"
                last_sent = time.monotonic()
            if SHUTTING_DOWN.is_set() or await request.is_disconnected():
                return
            await asyncio.sleep(SSE_POLL_SEC)
    finally:
        if fh is not None:
            fh.close()


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request):
    get_meta(job_id)
    return StreamingResponse(
        _event_stream(job_id, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- outputs, files, zip ---


def _guess_kind(name: str) -> str:
    ext = PurePosixPath(name).suffix.lower().lstrip(".")
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    return "file"


def list_outputs(meta: dict) -> list[dict]:
    if meta.get("kind") != "run" or meta.get("state") in ("created", "uploading"):
        return []
    job_id = meta["id"]
    jdir = JOBS_BASE / job_id
    pipe = PIPES.get(meta.get("pipeline_id") or "") or {}
    declared = {str(o.get("name")): o.get("type") for o in pipe.get("outputs", []) if o.get("name")}
    result, seen = [], set()

    def add(rel: str) -> None:
        if rel in seen:
            return
        try:
            path = safe_join(jdir, rel)
        except HTTPException:
            return
        if not path.is_file():
            return
        seen.add(rel)
        kind = declared.get(rel) or declared.get(PurePosixPath(rel).name) or _guess_kind(rel)
        result.append({"name": rel, "url": f"/files/{quote(job_id)}/{quote(rel)}", "type": kind,
                       "size": path.stat().st_size})

    for name in _output_names(meta):
        try:
            path = safe_join(jdir, name)
        except HTTPException:
            continue
        if path.is_dir():  # tolerate a directory: list the files inside
            for sub in sorted(path.rglob("*"))[:500]:
                if sub.is_file():
                    add(sub.relative_to(jdir).as_posix())
        else:
            add(PurePosixPath(name.replace("\\", "/")).as_posix())
    return result


@app.get("/api/jobs/{job_id}/outputs")
def job_outputs(job_id: str):
    return list_outputs(get_meta(job_id))


@app.get("/files/{job_id}/{path:path}")
def job_file(job_id: str, path: str, request: Request, download: bool = False):
    get_meta(job_id)
    file_path = safe_join(JOBS_BASE / job_id, path)
    if not file_path.is_file():
        raise HTTPException(404, "Файл не найден")
    return _file_response(request, file_path, download=download)


class _ZipSink:
    """Write-only, non-seekable buffer: zipfile then streams with data descriptors."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self._pos = 0

    def write(self, data) -> int:
        self._buf += data
        self._pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self._pos

    def flush(self) -> None:
        pass

    def pop(self) -> bytes:
        data = bytes(self._buf)
        self._buf.clear()
        return data


def _zip_stream(entries: list[tuple[Path, str]]):
    sink = _ZipSink()
    with zipfile.ZipFile(sink, "w", allowZip64=True) as zf:
        for path, arcname in entries:
            try:
                info = zipfile.ZipInfo.from_file(path, arcname)
                info.compress_type = zipfile.ZIP_DEFLATED if path.suffix.lower() in TEXT_EXT else zipfile.ZIP_STORED
                with open(path, "rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                    while chunk := src.read(CHUNK):
                        dst.write(chunk)
                        if len(sink._buf) >= CHUNK:
                            yield sink.pop()
            except OSError as exc:
                log.warning("zip: skipping %s: %s", path, exc)
            yield sink.pop()
    yield sink.pop()


@app.get("/api/jobs/{job_id}/zip")
def job_zip(job_id: str):
    meta = get_meta(job_id)
    jdir = JOBS_BASE / job_id
    entries: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(path: Path, arcname: str) -> None:
        if arcname not in seen and path.is_file() and not path.name.endswith((".part", ".tmp")):
            seen.add(arcname)
            entries.append((path, arcname))

    for sub in ("inputs", "logs"):
        root = jdir / sub
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                rel = path.relative_to(jdir)
                if any(part.startswith(".upload-") for part in rel.parts):
                    continue
                add(path, rel.as_posix())
    for extra in ("points.json", "mask.png"):
        add(jdir / extra, extra)
    for out in list_outputs(meta):
        add(safe_join(jdir, out["name"]), out["name"])
    return StreamingResponse(
        _zip_stream(entries),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{job_id}.zip"'},
    )


# --- pod ---


@app.post("/api/terminate")
def terminate_pod():
    key = os.environ.get("RUNPOD_API_KEY", "")
    pod_id = os.environ.get("RUNPOD_POD_ID", "")
    if not key or not pod_id:
        return {"ok": False, "message": "Terminate the pod in RunPod"}
    req = urllib.request.Request(
        f"https://rest.runpod.io/v1/pods/{quote(pod_id, safe='')}",
        method="DELETE",
        headers={"Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return {"ok": True, "status": resp.status, "message": f"RunPod: HTTP {resp.status}, pod is being terminated"}
    except urllib.error.HTTPError as exc:
        body = exc.read(500).decode("utf-8", "replace").strip()
        return {"ok": False, "status": exc.code, "message": f"RunPod API: HTTP {exc.code} {body}".strip()}
    except (urllib.error.URLError, OSError) as exc:
        return {"ok": False, "message": f"RunPod API request failed: {exc}"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("WEB_PORT", "8000")))
