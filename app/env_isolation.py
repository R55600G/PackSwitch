"""Strict project-local environment & cache isolation.

Ensures ALL temporary files, Python bytecode caches, pip caches, WebView2
profile caches, and working directories stay strictly inside this project's
(or portable executable's) directory and never pollute user profile or system folders.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

IS_FROZEN: bool = bool(getattr(sys, "frozen", False))

# Writable runtime root:
# - Portable EXE: folder containing PackSwitch.exe (keeps .cache & output right beside EXE)
# - Dev mode: project root folder
PROJECT_ROOT: Path = (
    Path(sys.executable).resolve().parent
    if IS_FROZEN
    else Path(__file__).resolve().parent.parent
)

# Read-only bundled resources root:
# - Portable EXE (PyInstaller --onedir): sys._MEIPASS (_internal/)
# - Dev mode: project root folder
BUNDLE_ROOT: Path = (
    Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)).resolve()
    if IS_FROZEN
    else PROJECT_ROOT
)

CACHE_ROOT: Path = PROJECT_ROOT / ".cache"
TMP_DIR: Path = CACHE_ROOT / "tmp"
WORK_DIR: Path = CACHE_ROOT / "work"
PYCACHE_DIR: Path = CACHE_ROOT / "pycache"
WEBVIEW_DIR: Path = CACHE_ROOT / "webview"
PIP_CACHE_DIR: Path = CACHE_ROOT / "pip"
OUTPUT_DIR: Path = PROJECT_ROOT / "output"

WEB_DIR: Path = BUNDLE_ROOT / "app" / "web"
ASSETS_DIR: Path = BUNDLE_ROOT / "app" / "assets"
APP_ICO_PATH: Path = ASSETS_DIR / "app.ico"
CONVERTER_DATA_DIR: Path = BUNDLE_ROOT / "app" / "converter" / "data"


def setup_isolation() -> None:
    """Create local cache directories and pin all runtime env vars inside the app folder."""
    for folder in (CACHE_ROOT, TMP_DIR, WORK_DIR, PYCACHE_DIR, WEBVIEW_DIR, PIP_CACHE_DIR, OUTPUT_DIR):
        folder.mkdir(parents=True, exist_ok=True)

    os.environ["TEMP"] = str(TMP_DIR)
    os.environ["TMP"] = str(TMP_DIR)
    os.environ["TMPDIR"] = str(TMP_DIR)
    os.environ["PIP_CACHE_DIR"] = str(PIP_CACHE_DIR)
    os.environ["PYTHONPYCACHEPREFIX"] = str(PYCACHE_DIR)
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(WEBVIEW_DIR)
    os.environ["XDG_CACHE_HOME"] = str(CACHE_ROOT)
    sys.pycache_prefix = str(PYCACHE_DIR)
    tempfile.tempdir = str(TMP_DIR)


# Enforce immediately on import
setup_isolation()
