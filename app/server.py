"""FastAPI local backend serving the Apple-style desktop UI & conversion jobs."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .env_isolation import OUTPUT_DIR, TMP_DIR, WEB_DIR, setup_isolation
from .converter.detector import inspect_pack
from .converter.pipeline import ConversionOptions, convert_pack
from .converter.versions import get_all_versions

setup_isolation()

UPLOAD_DIR = TMP_DIR / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="PackSwitch — MC Resource Pack Converter", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# In-memory job store (lightweight, zero disk pollution)
_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="packswitch")

# Optional pywebview window reference set by main.py for native dialogs
_DESKTOP_WINDOW: Any = None
_DIALOG_LOCK = threading.Lock()


def set_desktop_window(win: Any) -> None:
    global _DESKTOP_WINDOW
    _DESKTOP_WINDOW = win


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class InspectPathRequest(BaseModel):
    path: str


class ConvertRequest(BaseModel):
    source_path: str
    from_version: str = "auto"
    to_version: str = "26.3"
    output_dir: str | None = None
    output_name: str | None = None
    output_as_folder: bool = False
    shader_policy: str = "auto"
    gui_light: str = "none"
    skip_empty_sprites: bool = True
    sanitize_json: bool = True
    description_override: str | None = None


class OpenPathRequest(BaseModel):
    path: str
    select: bool = True


class OpenUrlRequest(BaseModel):
    url: str


class InstallToMinecraftRequest(BaseModel):
    pack_path: str
    minecraft_resourcepacks_dir: str | None = None


# ---------------------------------------------------------------------------
# Helper: Native Windows HiDPI file/folder dialog (pywebview or tkinter fallback)
# ---------------------------------------------------------------------------

def _run_on_desktop_ui_thread(window: Any, fn: Any) -> Any:
    """Marshal WinForms modal dialogs onto the owning STA UI thread to avoid COM/CLR hangs."""
    native = getattr(window, "native", None)
    if os.name == "nt" and native is not None and getattr(native, "InvokeRequired", False):
        from System import Action  # type: ignore[import-not-found]

        box: dict[str, Any] = {}

        def _invoke_target() -> None:
            try:
                box["res"] = fn()
            except BaseException as exc:  # noqa: BLE001
                box["err"] = exc

        native.Invoke(Action(_invoke_target))
        if "err" in box:
            raise box["err"]
        return box.get("res")
    return fn()


def _pick_dialog(mode: str) -> list[str]:
    """Open native Windows file/folder chooser cleanly on HiDPI displays."""
    if not _DIALOG_LOCK.acquire(blocking=False):
        return []
    try:
        if _DESKTOP_WINDOW is not None:
            import webview

            def _open_dialog() -> Any:
                if mode == "files":
                    return _DESKTOP_WINDOW.create_file_dialog(
                        webview.FileDialog.OPEN,
                        allow_multiple=True,
                        file_types=("Minecraft 材质包 (*.zip)", "所有文件 (*.*)"),
                    )
                return _DESKTOP_WINDOW.create_file_dialog(webview.FileDialog.FOLDER)

            res = _run_on_desktop_ui_thread(_DESKTOP_WINDOW, _open_dialog)
            return list(res) if res else []

        # Fallback via tkinter in a clean subprocess-free thread (Windows COM safe)
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            if mode == "files":
                paths = filedialog.askopenfilenames(
                    title="选择 Minecraft 材质包 (.zip)",
                    filetypes=[("Minecraft 材质包", "*.zip"), ("所有文件", "*.*")],
                )
                return list(paths) if paths else []
            title = "选择材质包文件夹" if mode == "folder" else "选择输出目录"
            p = filedialog.askdirectory(title=title)
            return [p] if p else []
        finally:
            root.destroy()
    finally:
        _DIALOG_LOCK.release()


def _detect_minecraft_resourcepacks() -> list[str]:
    """Find standard local Minecraft resourcepacks folders (read-only lookup)."""
    candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        candidates.append(Path(appdata) / ".minecraft" / "resourcepacks")
    # Common Chinese launcher paths (PCL2 / HMCL / BakaXL / Official)
    user_home = Path.home()
    candidates.extend([
        user_home / ".minecraft" / "resourcepacks",
        user_home / "AppData" / "Roaming" / ".minecraft" / "resourcepacks",
    ])
    found = []
    seen = set()
    for c in candidates:
        try:
            rp = c.resolve()
            if rp.is_dir() and str(rp).lower() not in seen:
                seen.add(str(rp).lower())
                found.append(str(rp))
        except OSError:
            pass
    return found


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

@app.get("/api/health")
def api_health() -> dict[str, Any]:
    return {
        "ok": True,
        "output_dir": str(OUTPUT_DIR),
        "minecraft_dirs": _detect_minecraft_resourcepacks(),
        "desktop_mode": _DESKTOP_WINDOW is not None,
    }


@app.get("/api/versions")
def api_versions() -> dict[str, Any]:
    versions = [v.to_dict() for v in get_all_versions()]
    return {
        "versions": list(reversed(versions)),  # Newest first for modern UX
        "latest_release": "26.3",
        "latest_all": versions[-1]["id"],
    }


@app.post("/api/dialog/pick")
def api_dialog_pick(payload: dict[str, str]) -> dict[str, Any]:
    mode = payload.get("mode", "files")
    if mode not in ("files", "folder", "output_dir"):
        raise HTTPException(status_code=400, detail="Invalid dialog mode")
    try:
        paths = _pick_dialog(mode)
        return {"paths": paths}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/inspect")
def api_inspect(req: InspectPathRequest) -> dict[str, Any]:
    p = Path(req.path)
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"找不到文件或目录：{req.path}")
    try:
        info = inspect_pack(p)
        return info.to_dict()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/upload")
async def api_upload(file: UploadFile = File(...)) -> dict[str, Any]:
    """Handle browser drag-and-drop uploads cleanly inside project-local .cache/tmp/uploads."""
    filename = Path(file.filename or "pack.zip").name
    dest = UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{filename}"
    try:
        with open(dest, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        info = inspect_pack(dest)
        data = info.to_dict()
        # Preserve clean original display name (without random prefix)
        data["name"] = Path(filename).stem
        return data
    except Exception as exc:
        dest.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc))


def _run_conversion_job(job_id: str, req: ConvertRequest) -> None:
    try:
        src = Path(req.source_path)
        out_dir = Path(req.output_dir) if req.output_dir else OUTPUT_DIR
        out_dir.mkdir(parents=True, exist_ok=True)

        # Clean display stem (strip internal upload uuid prefix if present)
        raw_stem = src.stem if src.is_file() else src.name
        if src.parent == UPLOAD_DIR and len(raw_stem) > 9 and raw_stem[8] == "_":
            raw_stem = raw_stem[9:]

        base_name = (req.output_name or f"{raw_stem} [MC {req.to_version}]").strip()
        # Sanitize illegal Windows filename chars
        for ch in '<>:"/\\|?*':
            base_name = base_name.replace(ch, "_")

        if req.output_as_folder:
            out_path = out_dir / base_name
        else:
            out_path = out_dir / (base_name if base_name.lower().endswith(".zip") else f"{base_name}.zip")

        opts = ConversionOptions(
            from_version=req.from_version,
            to_version=req.to_version,
            output_as_folder=req.output_as_folder,
            shader_policy=req.shader_policy,
            gui_light=req.gui_light,
            skip_empty_sprites=req.skip_empty_sprites,
            sanitize_json=req.sanitize_json,
            description_override=req.description_override,
        )

        def on_progress(step: int, total: int, name: str, detail: str) -> None:
            with _JOBS_LOCK:
                job = _JOBS.get(job_id)
                if job is not None:
                    job["progress"] = round(step / max(1, total) * 100)
                    job["step"] = step
                    job["total_steps"] = total
                    job["current_step_name"] = name
                    job["current_detail"] = detail
                    job["steps"].append({"step": step, "name": name, "detail": detail})

        res = convert_pack(src, out_path, opts, progress_cb=on_progress)
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["status"] = "completed" if res.success else "failed"
                job["progress"] = 100 if res.success else job["progress"]
                job["result"] = res.to_dict()
    except Exception as exc:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if job is not None:
                job["status"] = "failed"
                job["result"] = {"success": False, "error": str(exc)}


@app.post("/api/convert")
def api_convert(req: ConvertRequest) -> dict[str, Any]:
    src = Path(req.source_path)
    if not src.exists():
        raise HTTPException(status_code=404, detail=f"找不到源材质包：{req.source_path}")

    job_id = uuid.uuid4().hex[:12]
    with _JOBS_LOCK:
        _JOBS[job_id] = {
            "job_id": job_id,
            "status": "running",
            "progress": 2,
            "step": 0,
            "total_steps": 10,
            "current_step_name": "准备任务",
            "current_detail": "正在初始化隔离工作区…",
            "steps": [],
            "result": None,
        }

    _EXECUTOR.submit(_run_conversion_job, job_id, req)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def api_job_status(job_id: str) -> dict[str, Any]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="找不到转换任务")
        return {**job, "steps": list(job["steps"])}


@app.post("/api/open")
def api_open_path(req: OpenPathRequest) -> dict[str, Any]:
    p = Path(req.path)
    if not p.exists():
        raise HTTPException(status_code=404, detail="目标路径不存在")
    try:
        resolved = os.path.normpath(str(p.resolve()))
        if os.name == "nt":
            if req.select and p.is_file():
                # Pass raw command string so Windows explorer receives /select,"<path>" cleanly
                # (list2cmdline would wrap "/select,..." in quotes and make Explorer fall back to Documents!)
                subprocess.Popen(f'explorer.exe /select,"{resolved}"')
            elif p.is_dir():
                subprocess.Popen(f'explorer.exe "{resolved}"')
            else:
                os.startfile(resolved)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/open-url")
def api_open_url(req: OpenUrlRequest) -> dict[str, Any]:
    url = req.url.strip()
    if not (url.startswith("https://") or url.startswith("http://")):
        raise HTTPException(status_code=400, detail="仅支持打开 http/https 外部链接")
    try:
        if os.name == "nt":
            os.startfile(url)
        else:
            webbrowser.open(url)
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/install-to-game")
def api_install_to_game(req: InstallToMinecraftRequest) -> dict[str, Any]:
    src = Path(req.pack_path)
    if not src.exists():
        raise HTTPException(status_code=404, detail="转换后的材质包文件不存在")

    target_dir_str = req.minecraft_resourcepacks_dir
    if not target_dir_str:
        detected = _detect_minecraft_resourcepacks()
        if detected:
            target_dir_str = detected[0]
        else:
            picked = _pick_dialog("folder")
            if not picked:
                return {"ok": False, "cancelled": True}
            target_dir_str = picked[0]

    target_dir = Path(target_dir_str)
    target_dir.mkdir(parents=True, exist_ok=True)
    dst = target_dir / src.name
    try:
        # Guard against deleting/overwriting the exact same file or folder when output_dir == resourcepacks
        if src.resolve() == dst.resolve():
            return {"ok": True, "installed_path": str(dst.resolve())}
        if src.is_dir():
            if dst.is_dir():
                shutil.rmtree(dst)
            elif dst.exists():
                dst.unlink()
            shutil.copytree(src, dst)
        else:
            if dst.is_dir():
                shutil.rmtree(dst)
            shutil.copy2(src, dst)
        return {"ok": True, "installed_path": str(dst.resolve())}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/api/cleanup-cache")
def api_cleanup_cache() -> dict[str, Any]:
    """Clean temporary uploaded files & work dirs strictly inside .cache."""
    cleaned = 0
    for d in (UPLOAD_DIR,):
        if d.is_dir():
            for child in list(d.iterdir()):
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                    cleaned += 1
                except OSError:
                    pass
    return {"ok": True, "cleaned": cleaned}


# Mount frontend assets & index
app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/favicon.ico")
def serve_favicon() -> FileResponse:
    return FileResponse(str(WEB_DIR / "favicon.ico"))


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(str(WEB_DIR / "index.html"))
