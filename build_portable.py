"""Build a 100% self-contained, zero-pollution Windows Portable edition of PackSwitch.

All caches, intermediate PyInstaller build artifacts, and config files stay strictly
inside `.cache/` and never pollute `%TEMP%` or `%LOCALAPPDATA%`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE_ROOT = ROOT / ".cache"
TMP_DIR = CACHE_ROOT / "tmp"
PYCACHE_DIR = CACHE_ROOT / "pycache"
PYI_CONFIG_DIR = CACHE_ROOT / "pyinstaller"
PYI_BUILD_DIR = CACHE_ROOT / "pyinstaller_build"
DIST_ROOT = ROOT / "dist"
PORTABLE_NAME = "PackSwitch_Portable"
PORTABLE_DIR = DIST_ROOT / PORTABLE_NAME
PORTABLE_ZIP = DIST_ROOT / f"{PORTABLE_NAME}.zip"


VERSION_INFO_TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0),
    prodvers=(1, 0, 0, 0),
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '080404B0',
          [
            StringStruct('CompanyName', 'PackSwitch'),
            StringStruct('FileDescription', 'PackSwitch · Minecraft 材质包全版本转换器 (1.7 - 26.4)'),
            StringStruct('FileVersion', '1.0.0.0'),
            StringStruct('InternalName', 'PackSwitch'),
            StringStruct('OriginalFilename', 'PackSwitch.exe'),
            StringStruct('ProductName', 'PackSwitch'),
            StringStruct('ProductVersion', '1.0.0'),
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""

PORTABLE_README = """==================================================
  PackSwitch · Minecraft 材质包全版本转换器（便携版）
==================================================

1. 直接双击 `PackSwitch.exe` 即可运行，无需安装 Python 或任何运行库。
2. 支持 Minecraft Java Edition 1.7.2 至 26.4（含 26.3 正式版）全系双向转换。
3. 绿色免安装、零外部污染：
   - 转换完成的材质包默认保存在本目录的 `output\\` 文件夹内；
   - 所有临时工作区与 WebView2 缓存全部严格隔离在本目录的 `.cache\\` 内，
     不会向系统盘或用户目录写入垃圾文件。
4. 整个文件夹可直接复制到 U 盘或其他 Windows 电脑直接运行。
   如需彻底卸载，直接删除本文件夹即可。

作者主页：@浪神玩游戏 (https://space.bilibili.com/511065051)
"""


def build_portable() -> None:
    for d in (TMP_DIR, PYCACHE_DIR, PYI_CONFIG_DIR, PYI_BUILD_DIR, DIST_ROOT):
        d.mkdir(parents=True, exist_ok=True)

    ico_path = ROOT / "app" / "assets" / "app.ico"
    if not ico_path.is_file():
        raise FileNotFoundError(f"Missing icon file: {ico_path}")

    version_file = PYI_BUILD_DIR / "version_info.txt"
    version_file.write_text(VERSION_INFO_TEMPLATE, encoding="utf-8")

    # Clean previous portable build outputs cleanly
    if PORTABLE_DIR.exists():
        shutil.rmtree(PORTABLE_DIR)
    temp_out_dir = DIST_ROOT / "PackSwitch"
    if temp_out_dir.exists():
        shutil.rmtree(temp_out_dir)

    env = os.environ.copy()
    env["TEMP"] = str(TMP_DIR)
    env["TMP"] = str(TMP_DIR)
    env["TMPDIR"] = str(TMP_DIR)
    env["PYTHONPYCACHEPREFIX"] = str(PYCACHE_DIR)
    env["PYINSTALLER_CONFIG_DIR"] = str(PYI_CONFIG_DIR)
    env["XDG_CACHE_HOME"] = str(CACHE_ROOT)

    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "PackSwitch",
        "--icon",
        str(ico_path),
        "--version-file",
        str(version_file),
        "--distpath",
        str(DIST_ROOT),
        "--workpath",
        str(PYI_BUILD_DIR / "work"),
        "--specpath",
        str(PYI_BUILD_DIR),
        # App static & data resources
        "--add-data",
        f"{ROOT / 'app' / 'web'}{sep}app/web",
        "--add-data",
        f"{ROOT / 'app' / 'converter' / 'data'}{sep}app/converter/data",
        "--add-data",
        f"{ROOT / 'app' / 'assets' / 'app.ico'}{sep}app/assets",
        "--add-data",
        f"{ROOT / 'app' / 'assets' / 'app_icon.png'}{sep}app/assets",
        # Required dynamic runtime packages & native DLLs
        "--collect-all",
        "webview",
        "--collect-all",
        "pythonnet",
        "--collect-all",
        "clr_loader",
        "--collect-submodules",
        "uvicorn",
        "--collect-submodules",
        "app",
        "--hidden-import",
        "anyio._backends._asyncio",
        "--hidden-import",
        "multipart",
        "--hidden-import",
        "python_multipart",
        # Exclude unused dev/test bloat
        "--exclude-module",
        "pytest",
        "--exclude-module",
        "_pytest",
        "--exclude-module",
        "httpx",
        "--exclude-module",
        "httpcore",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "pygments",
        str(ROOT / "run_packswitch.py"),
    ]

    print("[build_portable] Running PyInstaller...")
    subprocess.run(cmd, env=env, cwd=str(ROOT), check=True)

    # Rename dist/PackSwitch -> dist/PackSwitch_Portable and add clean README + empty output dir
    temp_out_dir.rename(PORTABLE_DIR)
    (PORTABLE_DIR / "output").mkdir(exist_ok=True)
    (PORTABLE_DIR / "使用说明.txt").write_text(PORTABLE_README.replace("\n", "\r\n"), encoding="utf-8")

    # Package clean ZIP archive ready for sharing / moving
    if PORTABLE_ZIP.exists():
        PORTABLE_ZIP.unlink()
    print(f"[build_portable] Packing {PORTABLE_ZIP.name}...")
    with zipfile.ZipFile(PORTABLE_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(PORTABLE_DIR.rglob("*")):
            if file_path.is_file():
                arcname = Path(PORTABLE_NAME) / file_path.relative_to(PORTABLE_DIR)
                zf.write(file_path, arcname.as_posix())
        # Ensure empty output directory is included
        zf.writestr(f"{PORTABLE_NAME}/output/", "")

    dir_mb = sum(f.stat().st_size for f in PORTABLE_DIR.rglob("*") if f.is_file()) / (1024 * 1024)
    zip_mb = PORTABLE_ZIP.stat().st_size / (1024 * 1024)
    print(f"[build_portable] DONE! Folder: {PORTABLE_DIR} ({dir_mb:.1f} MB) | ZIP: {PORTABLE_ZIP} ({zip_mb:.1f} MB)")


if __name__ == "__main__":
    build_portable()
