"""Robust ZIP/folder pack extraction, encoding recovery, nested-root unwrapping, and lenient-to-strict JSON IO."""

from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

JUNK_NAMES = {"__MACOSX", ".DS_Store", "Thumbs.db", "desktop.ini"}

# Legal Minecraft ResourceLocation path characters (1.11+)
ILLEGAL_PATH_CHARS = re.compile(r"[^a-z0-9/._\-]")


def decode_zip_filename(info: zipfile.ZipInfo) -> str:
    """Recover correct UTF-8 / GBK / Shift-JIS filenames from Windows-created ZIPs."""
    name = info.filename
    # Bit 11 (0x800) indicates UTF-8 encoding in the ZIP specification
    if info.flag_bits & 0x800:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:
        return name
    for enc in ("utf-8", "gb18030", "gbk", "shift_jis", "cp1252"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return name


def _is_junk_parts(parts: tuple[str, ...]) -> bool:
    for p in parts:
        if p in JUNK_NAMES or p.startswith("._"):
            return True
    return False


def _sanitize_rel_path(raw_name: str) -> Path | None:
    """Prevent ZipSlip traversal and drop junk OS files."""
    normalized = raw_name.replace("\\", "/").strip("/")
    if not normalized:
        return None
    parts = tuple(p for p in normalized.split("/") if p and p != ".")
    if not parts or any(p == ".." or ":" in p for p in parts):
        return None
    if _is_junk_parts(parts):
        return None
    return Path(*parts)


def find_pack_root(extracted_dir: Path) -> tuple[Path, bool]:
    """Locate the actual resource pack root (unwrapping accidental wrapper folders).

    Returns (pack_root, was_unwrapped).
    """
    def _has_marker(folder: Path) -> bool:
        for child in folder.iterdir():
            low = child.name.lower()
            if low == "pack.mcmeta" and child.is_file():
                return True
            if low == "assets" and child.is_dir():
                return True
        return False

    if _has_marker(extracted_dir):
        return extracted_dir, False

    # Search up to depth 4 for a single meaningful nested pack root
    candidates: list[tuple[int, Path]] = []
    for root, dirs, files in os.walk(extracted_dir):
        dirs[:] = [d for d in dirs if d not in JUNK_NAMES]
        p = Path(root)
        rel_depth = len(p.relative_to(extracted_dir).parts)
        if rel_depth > 4:
            dirs[:] = []
            continue
        lower_files = {f.lower() for f in files}
        lower_dirs = {d.lower() for d in dirs}
        if "pack.mcmeta" in lower_files or "assets" in lower_dirs:
            candidates.append((rel_depth, p))

    if candidates:
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1], True

    return extracted_dir, False


def normalize_top_level_casing(pack_root: Path) -> None:
    """Normalize root-level Pack.mcmeta / ASSETS / Pack.png casing safely on Windows NTFS."""
    for child in list(pack_root.iterdir()):
        low = child.name.lower()
        if low in ("pack.mcmeta", "pack.png", "assets") and child.name != low:
            rename_case_safe(child, pack_root / low)
    assets = pack_root / "assets"
    if assets.is_dir():
        for ns in list(assets.iterdir()):
            if ns.is_dir() and ns.name.lower() == "minecraft" and ns.name != "minecraft":
                rename_case_safe(ns, assets / "minecraft")


def extract_pack(source: Path, dest_dir: Path) -> tuple[Path, list[str]]:
    """Extract a .zip archive or copy a resource pack directory into dest_dir.

    Returns (pack_root, notes).
    """
    notes: list[str] = []
    dest_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = dest_dir / "_raw"
    if raw_dir.exists():
        shutil.rmtree(raw_dir)
    raw_dir.mkdir(parents=True, exist_ok=True)

    if source.is_dir():
        def _ignore(_src: str, names: list[str]) -> set[str]:
            return {n for n in names if n in JUNK_NAMES or n.startswith("._")}
        shutil.copytree(source, raw_dir, dirs_exist_ok=True, ignore=_ignore)
    elif source.is_file() and zipfile.is_zipfile(source):
        recovered_names = 0
        with zipfile.ZipFile(source, "r") as zf:
            for info in zf.infolist():
                decoded = decode_zip_filename(info)
                if decoded != info.filename:
                    recovered_names += 1
                rel = _sanitize_rel_path(decoded)
                if rel is None:
                    continue
                target = raw_dir / rel
                if info.is_dir() or decoded.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_f, open(target, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
        if recovered_names:
            notes.append(f"修复了 {recovered_names} 个非 UTF-8 编码的 ZIP 文件名")
    else:
        raise ValueError(f"不支持的材质包格式（请提供 .zip 压缩包或文件夹）: {source}")

    root, unwrapped = find_pack_root(raw_dir)
    if unwrapped:
        notes.append(f"自动解包了多余的嵌套目录: {root.relative_to(raw_dir).as_posix()}")

    # Move final pack root cleanly to dest_dir / "pack"
    pack_dir = dest_dir / "pack"
    if pack_dir.exists():
        shutil.rmtree(pack_dir)
    shutil.move(str(root), str(pack_dir))
    if raw_dir.exists():
        shutil.rmtree(raw_dir, ignore_errors=True)

    normalize_top_level_casing(pack_dir)
    return pack_dir, notes


def package_pack(pack_root: Path, output_path: Path, as_folder: bool = False) -> Path:
    """Package converted pack_root cleanly into a .zip file or output directory."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if as_folder:
        if output_path.exists():
            shutil.rmtree(output_path)
        shutil.copytree(pack_root, output_path)
        return output_path

    if output_path.suffix.lower() != ".zip":
        output_path = output_path.with_suffix(".zip")

    tmp_zip = output_path.with_suffix(".zip.tmp")
    if tmp_zip.exists():
        tmp_zip.unlink()

    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(pack_root.rglob("*")):
            if file_path.is_dir():
                continue
            rel = file_path.relative_to(pack_root)
            if _is_junk_parts(rel.parts):
                continue
            arcname = rel.as_posix()
            zf.write(file_path, arcname)

    if output_path.exists():
        output_path.unlink()
    tmp_zip.replace(output_path)
    return output_path


def rename_case_safe(src: Path, dst: Path) -> bool:
    """Safely rename a file or directory on case-insensitive filesystems (Windows NTFS)."""
    if not src.exists():
        return False
    # IMPORTANT: Path.__eq__ is case-insensitive on Windows! Must compare exact string paths.
    if str(src) == str(dst):
        return True
    dst.parent.mkdir(parents=True, exist_ok=True)

    # Check if src and dst refer to the exact same inode/path ignoring case
    same_path_ci = str(src.resolve()).lower() == str(dst.resolve()).lower()
    if same_path_ci:
        tmp = src.with_name(f"__case_tmp_{os.getpid()}_{src.name}")
        counter = 0
        while tmp.exists():
            counter += 1
            tmp = src.with_name(f"__case_tmp_{counter}_{src.name}")
        src.rename(tmp)
        tmp.rename(dst)
        return True

    if dst.exists():
        if dst.is_dir() and src.is_dir():
            merge_dirs(src, dst)
            return True
        if dst.is_file():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
    shutil.move(str(src), str(dst))
    return True


def merge_dirs(src: Path, dst: Path) -> None:
    """Merge directory src into dst recursively, removing src afterwards."""
    dst.mkdir(parents=True, exist_ok=True)
    for item in list(src.iterdir()):
        target = dst / item.name
        if item.is_dir():
            if target.exists() and target.is_dir():
                merge_dirs(item, target)
            else:
                if target.exists():
                    target.unlink()
                shutil.move(str(item), str(target))
        else:
            if not target.exists():
                shutil.move(str(item), str(target))
            else:
                # Preserve destination if already exists; overwrite only if newer/needed
                item.unlink()
    shutil.rmtree(src, ignore_errors=True)


def move_asset_with_mcmeta(src: Path, dst: Path, overwrite: bool = True) -> bool:
    """Move an asset file along with its companion .mcmeta file if present."""
    moved = False
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists() or overwrite:
            rename_case_safe(src, dst)
            moved = True
    src_meta = src.with_name(src.name + ".mcmeta")
    if src_meta.is_file():
        dst_meta = dst.with_name(dst.name + ".mcmeta")
        dst_meta.parent.mkdir(parents=True, exist_ok=True)
        if not dst_meta.exists() or overwrite:
            rename_case_safe(src_meta, dst_meta)
    return moved


def copy_asset_with_mcmeta(src: Path, dst: Path, overwrite: bool = False) -> bool:
    """Copy an asset file along with its companion .mcmeta file if present."""
    copied = False
    if src.is_file() and (overwrite or not dst.exists()):
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied = True
    src_meta = src.with_name(src.name + ".mcmeta")
    if src_meta.is_file():
        dst_meta = dst.with_name(dst.name + ".mcmeta")
        if overwrite or not dst_meta.exists():
            dst_meta.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_meta, dst_meta)
    return copied


def _strip_json_comments(text: str) -> str:
    """Remove // and /* */ comments from JSON while preserving strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escaped = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_str = False
            i += 1
        else:
            if c == '"':
                in_str = True
                out.append(c)
                i += 1
            elif c == "/" and i + 1 < n and text[i + 1] == "/":
                i += 2
                while i < n and text[i] not in ("\r", "\n"):
                    i += 1
            elif c == "/" and i + 1 < n and text[i + 1] == "*":
                i += 2
                while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                    i += 1
                i += 2
            else:
                out.append(c)
                i += 1
    return "".join(out)


def _strip_trailing_commas(text: str) -> str:
    """Remove trailing commas before ] or } outside of strings."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    escaped = False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_str = False
            i += 1
        else:
            if c == '"':
                in_str = True
                out.append(c)
                i += 1
            elif c == ",":
                j = i + 1
                while j < n and text[j] in " \t\r\n":
                    j += 1
                if j < n and text[j] in "}]":
                    i += 1
                    continue
                out.append(c)
                i += 1
            else:
                out.append(c)
                i += 1
    return "".join(out)


def read_text_tolerant(path: Path) -> str:
    """Read text file tolerating UTF-8 BOM, GB18030, and Latin-1."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def read_json_lenient(path: Path) -> tuple[Any | None, bool, str | None]:
    """Parse JSON tolerating BOM, comments, trailing commas, and control chars.

    Returns (data, was_repaired, error_message).
    """
    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        return None, False, str(exc)

    has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    text = read_text_tolerant(path)

    # First attempt strict standard JSON
    try:
        data = json.loads(text)
        return data, has_bom, None
    except json.JSONDecodeError:
        pass

    # Repair pass: strip comments, trailing commas, and raw control chars
    cleaned = _strip_json_comments(text)
    cleaned = _strip_trailing_commas(cleaned)
    try:
        data = json.loads(cleaned, strict=False)
        return data, True, None
    except json.JSONDecodeError as exc:
        # Final fallback: replace unescaped newlines inside quoted strings
        try:
            repaired = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', cleaned)
            data = json.loads(repaired, strict=False)
            return data, True, None
        except json.JSONDecodeError:
            return None, False, str(exc)


def write_json_strict(path: Path, data: Any, indent: int = 2) -> None:
    """Write strictly valid UTF-8 (no BOM) JSON compatible with Minecraft 1.21.6+."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=indent)
    path.write_text(content + "\n", encoding="utf-8", newline="\n")


def cleanup_empty_dirs(root: Path) -> None:
    """Remove empty subdirectories beneath root."""
    if not root.is_dir():
        return
    for dirpath, _dirnames, _filenames in os.walk(root, topdown=False):
        p = Path(dirpath)
        if p == root:
            continue
        try:
            if not any(p.iterdir()):
                p.rmdir()
        except OSError:
            pass
