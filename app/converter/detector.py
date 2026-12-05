"""Smart Minecraft Resource Pack inspector & version auto-detector (1.7 – 26.4)."""

from __future__ import annotations

import base64
import io
import os
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from .io_utils import (
    _strip_json_comments,
    _strip_trailing_commas,
    _win_long_path,
    decode_zip_filename,
    read_json_lenient,
    resolve_folder_pack_source,
)
from .versions import VersionInfo, guess_version_by_pack_format, resolve_version

MC_COLOR_RE = re.compile(r"§[0-9a-fk-orA-FK-OR]")


def strip_mc_formatting(desc: Any) -> str:
    """Extract clean plain-text description from string, list, or JSON text component."""
    if isinstance(desc, str):
        return MC_COLOR_RE.sub("", desc).strip()
    if isinstance(desc, list):
        return "".join(strip_mc_formatting(item) for item in desc).strip()
    if isinstance(desc, dict):
        parts = [strip_mc_formatting(desc.get("text", ""))]
        if "extra" in desc:
            parts.append(strip_mc_formatting(desc["extra"]))
        return "".join(parts).strip()
    return str(desc or "").strip()


@dataclass
class PackInspection:
    path: str
    name: str
    is_zip: bool
    size_bytes: int
    total_files: int
    texture_count: int
    model_count: int
    sound_count: int
    shader_count: int
    has_pack_mcmeta: bool
    has_optifine: bool
    has_mcpatcher: bool
    has_shaders: bool
    is_nested_root: bool
    nested_prefix: str
    description: str
    declared_format: str | None
    detected_version: str
    detected_group: str
    detection_confidence: str  # "high" | "medium" | "low"
    evidence: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    icon_data_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "name": self.name,
            "is_zip": self.is_zip,
            "size_bytes": self.size_bytes,
            "total_files": self.total_files,
            "texture_count": self.texture_count,
            "model_count": self.model_count,
            "sound_count": self.sound_count,
            "shader_count": self.shader_count,
            "has_pack_mcmeta": self.has_pack_mcmeta,
            "has_optifine": self.has_optifine,
            "has_mcpatcher": self.has_mcpatcher,
            "has_shaders": self.has_shaders,
            "is_nested_root": self.is_nested_root,
            "nested_prefix": self.nested_prefix,
            "description": self.description,
            "declared_format": self.declared_format,
            "detected_version": self.detected_version,
            "detected_group": self.detected_group,
            "detection_confidence": self.detection_confidence,
            "evidence": self.evidence,
            "warnings": self.warnings,
            "icon_data_url": self.icon_data_url,
        }


def _make_icon_data_url(raw_png: bytes | None) -> str | None:
    if not raw_png:
        return None
    try:
        with Image.open(io.BytesIO(raw_png)) as img:
            img = img.convert("RGBA")
            img.thumbnail((128, 128), Image.Resampling.NEAREST if max(img.size) <= 64 else Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/png;base64,{b64}"
    except Exception:
        return None


def _parse_mcmeta_bytes(raw: bytes | None) -> tuple[dict[str, Any] | None, bool]:
    if not raw:
        return None, False
    import json
    text = raw.decode("utf-8-sig", errors="replace")
    try:
        return json.loads(text), False
    except json.JSONDecodeError:
        cleaned = _strip_trailing_commas(_strip_json_comments(text))
        try:
            return json.loads(cleaned, strict=False), True
        except Exception:
            return None, True


def _detect_version_from_signals(
    rel_paths: set[str],
    mcmeta: dict[str, Any] | None,
) -> tuple[VersionInfo, str, list[str], str | None]:
    """Combine pack.mcmeta metadata with structural asset signatures to infer the real MC version."""
    evidence: list[str] = []
    declared_ver: VersionInfo | None = None
    declared_label: str | None = None

    if isinstance(mcmeta, dict) and isinstance(mcmeta.get("pack"), dict):
        p = mcmeta["pack"]
        if "max_format" in p or "min_format" in p:
            max_f = p.get("max_format")
            min_f = p.get("min_format")
            # Preserve exact [major, minor] from min_format when max_format is the matching scalar major int
            if (
                isinstance(max_f, int)
                and isinstance(min_f, list)
                and len(min_f) >= 2
                and min_f[0] == max_f
            ):
                fmt = min_f
            else:
                fmt = max_f if max_f is not None else min_f
            declared_ver = guess_version_by_pack_format(fmt)
            declared_label = str(fmt)
            evidence.append(f"pack.mcmeta 声明 min/max_format: {min_f} ~ {max_f}")
        elif "pack_format" in p:
            pf = p["pack_format"]
            declared_ver = guess_version_by_pack_format(pf)
            declared_label = str(pf)
            evidence.append(f"pack.mcmeta 声明 pack_format: {pf}")

    low_paths = {x.lower() for x in rel_paths}

    # Structural heuristics ordered newest -> oldest
    structural_ver: VersionInfo | None = None

    def has_prefix(pref: str) -> bool:
        return any(x.startswith(pref) for x in low_paths)

    def has_any(*candidates: str) -> bool:
        return any(c in low_paths for c in candidates)

    if has_prefix("assets/minecraft/textures/gui/sprites/friends/tab"):
        structural_ver = resolve_version("26.4")
        evidence.append("检测到 26.4 新版好友界面精灵图")
    elif has_prefix("assets/minecraft/textures/palettes/trim/"):
        structural_ver = resolve_version("26.3")
        evidence.append("检测到 26.3 盔甲纹饰调色板目录 palettes/trim/")
    elif has_any(
        "assets/minecraft/textures/block/bed_down.png",
        "assets/minecraft/textures/block/oak_sign.png",
        "assets/minecraft/textures/block/purpur_pillar_side.png",
        "assets/minecraft/textures/block/quartz_pillar_side.png",
    ):
        structural_ver = resolve_version("26.2")
        evidence.append("检测到 26.2 方块化床/告示牌贴图结构")
    elif has_any(
        "assets/minecraft/textures/entity/cat/cat_black.png",
        "assets/minecraft/textures/entity/cow/cow_temperate.png",
        "assets/minecraft/textures/entity/pig/pig_temperate.png",
        "assets/minecraft/textures/entity/shield/shield_base.png",
        "assets/minecraft/textures/entity/trident/trident.png",
        "assets/minecraft/textures/entity/minecart/minecart.png",
    ):
        structural_ver = resolve_version("26.1.2")
        evidence.append("检测到 26.1 重构实体贴图路径")
    elif has_prefix("assets/minecraft/textures/environment/celestial/"):
        structural_ver = resolve_version("1.21.11")
        evidence.append("检测到 1.21.11 celestial/ 天体独立贴图")
    elif has_any("assets/minecraft/textures/block/iron_chain.png", "assets/minecraft/textures/item/iron_chain.png"):
        structural_ver = resolve_version("1.21.10")
        evidence.append("检测到 1.21.9+ iron_chain 贴图")
    elif has_any(
        "assets/minecraft/textures/misc/enchanted_glint_armor.png",
        "assets/minecraft/textures/entity/cow/temperate_cow.png",
        "assets/minecraft/textures/entity/pig/temperate_pig.png",
        "assets/minecraft/textures/entity/chicken/temperate_chicken.png",
    ):
        structural_ver = resolve_version("1.21.5")
        evidence.append("检测到 1.21.5 生物变种或 enchanted_glint_armor 贴图")
    elif has_prefix("assets/minecraft/items/") or has_prefix("assets/minecraft/equipment/"):
        structural_ver = resolve_version("1.21.4")
        evidence.append("检测到 1.21.4+ items/ 物品模型定义目录")
    elif has_prefix("assets/minecraft/textures/entity/equipment/") or has_prefix("assets/minecraft/post_effect/"):
        structural_ver = resolve_version("1.21.3")
        evidence.append("检测到 1.21.2+ entity/equipment/ 装备贴图目录")
    elif has_prefix("assets/minecraft/textures/map/decorations/") or has_any("assets/minecraft/textures/item/turtle_scute.png"):
        structural_ver = resolve_version("1.20.6")
        evidence.append("检测到 1.20.5+ map/decorations/ 地图图标切片")
    elif has_any("assets/minecraft/textures/block/short_grass.png", "assets/minecraft/textures/item/short_grass.png"):
        structural_ver = resolve_version("1.20.4")
        evidence.append("检测到 1.20.3+ short_grass 重命名")
    elif has_prefix("assets/minecraft/textures/gui/sprites/"):
        structural_ver = resolve_version("1.20.2")
        evidence.append("检测到 1.20.2+ gui/sprites/ 界面切片目录")
    elif has_any("assets/minecraft/textures/misc/enchanted_glint_item.png", "assets/minecraft/textures/gui/slider.png"):
        structural_ver = resolve_version("1.19.4")
        evidence.append("检测到 1.19.4 附魔光效分离 / slider.png")
    elif has_prefix("assets/minecraft/atlases/"):
        structural_ver = resolve_version("1.19.3")
        evidence.append("检测到 1.19.3+ atlases/ 图集定义")
    elif has_any("assets/minecraft/textures/entity/chest/normal_left.png", "assets/minecraft/textures/entity/chest/normal_right.png"):
        structural_ver = resolve_version("1.15.2")
        evidence.append("检测到 1.15+ 左右拆分大箱子贴图")
    elif has_prefix("assets/minecraft/textures/mob_effect/") or has_any("assets/minecraft/textures/particle/generic_0.png"):
        structural_ver = resolve_version("1.14.4")
        evidence.append("检测到 1.14+ 独立粒子与状态效果贴图")
    elif has_prefix("assets/minecraft/textures/block/") or has_prefix("assets/minecraft/textures/item/"):
        structural_ver = resolve_version("1.13.2")
        evidence.append("检测到 1.13+ 扁平化目录 (textures/block, textures/item)")
    elif has_prefix("assets/minecraft/textures/blocks/") or has_prefix("assets/minecraft/textures/items/"):
        # Pre-1.13 pack! Distinguish 1.7 / 1.8 / 1.9-1.10 / 1.11-1.12
        has_uppercase_lang = any(
            p.startswith("assets/minecraft/lang/") and p.endswith(".lang") and p != p.lower()
            for p in rel_paths
        )
        has_lowercase_lang = any(
            p.startswith("assets/minecraft/lang/") and p.endswith(".lang") and p == p.lower()
            for p in rel_paths
        )
        has_models = has_prefix("assets/minecraft/models/") or has_prefix("assets/minecraft/blockstates/")
        has_1_9_items = has_any(
            "assets/minecraft/textures/items/compass_00.png",
            "assets/minecraft/textures/items/elytra.png",
            "assets/minecraft/textures/entity/shield_base.png",
        )
        if has_lowercase_lang and not has_uppercase_lang:
            structural_ver = resolve_version("1.12.2")
            evidence.append("检测到 1.11–1.12 扁平化前结构 (blocks/items + 小写 lang)")
        elif has_1_9_items:
            structural_ver = resolve_version("1.10.2")
            evidence.append("检测到 1.9–1.10 特征贴图 (compass_00 / elytra / shield)")
        elif has_models:
            structural_ver = resolve_version("1.8.9")
            evidence.append("检测到 1.8 特征结构 (blocks/items + models/)")
        else:
            structural_ver = resolve_version("1.7.10")
            evidence.append("检测到 1.7/1.8 经典旧版贴图目录 (blocks/items)")

    # Reconcile declared vs structural
    if declared_ver and structural_ver:
        # If pack.mcmeta says format 4 (1.13–1.14), refine with structural 1.13 vs 1.14
        if declared_ver.pack_format == 4 and structural_ver.order in (162, 174):
            return structural_ver, "high", evidence, declared_label
        # If pack.mcmeta says format 1 (1.7–1.8), refine 1.7 vs 1.8
        if declared_ver.pack_format == 1 and structural_ver.order in (105, 119):
            return structural_ver, "high", evidence, declared_label
        # If pack.mcmeta is modern (>= 1.15) and structural is just an older baseline feature (e.g. a pack only changing blocks), trust declared
        if declared_ver.order >= structural_ver.order:
            # Except when declared is clearly legacy (<= 1.12) while pack has 1.13+ textures/block/, OR vice versa
            if declared_ver.order >= 160 and structural_ver.order < 160:
                evidence.append("注意：pack.mcmeta 版本偏高，但实际文件结构仍为 1.12 及以前格式，按实际结构识别")
                return structural_ver, "medium", evidence, declared_label
            return declared_ver, "high", evidence, declared_label
        else:
            # Structural features are NEWER than declared pack_format!
            evidence.append(f"实际资产特征 ({structural_ver.id}) 新于 pack.mcmeta 声明 ({declared_ver.id})，以实际结构为准")
            return structural_ver, "medium", evidence, declared_label

    if declared_ver:
        return declared_ver, "high", evidence, declared_label
    if structural_ver:
        return structural_ver, "medium", evidence, declared_label

    evidence.append("未找到明确的 pack.mcmeta 或版本特征，默认按 1.20.1 处理（可手动调整）")
    return resolve_version("1.20.1"), "low", evidence, declared_label


def inspect_pack(source: Path) -> PackInspection:
    """Fast inspection of a resource pack (.zip or folder) without unpacking everything to disk."""
    source = Path(source)
    if not source.exists():
        raise FileNotFoundError(f"找不到路径: {source}")

    rel_entries: dict[str, bytes | None] = {}
    size_bytes = 0
    is_zip = False
    warnings: list[str] = []
    mcmeta_read_errors: dict[str, str] = {}

    if source.is_dir():
        source, step_up_note = resolve_folder_pack_source(source)
        if step_up_note:
            warnings.append(step_up_note)

    if source.is_file() and zipfile.is_zipfile(source):
        is_zip = True
        size_bytes = source.stat().st_size
        with zipfile.ZipFile(source, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                decoded = decode_zip_filename(info).replace("\\", "/").strip("/")
                parts = decoded.split("/") if decoded else []
                if (
                    not parts
                    or parts[0] == "__MACOSX"
                    or any(pt in (".DS_Store", "Thumbs.db", "desktop.ini") or pt.startswith("._") for pt in parts)
                ):
                    continue
                low = decoded.lower()
                # Only read actual pack.mcmeta and pack.png bytes during fast inspection
                if low in ("pack.mcmeta", "pack.png") or low.endswith("/pack.mcmeta") or low.endswith("/pack.png"):
                    try:
                        rel_entries[decoded] = zf.read(info)
                    except Exception:
                        rel_entries[decoded] = None
                else:
                    rel_entries[decoded] = None
    elif source.is_dir():
        for dirpath, dirnames, filenames in os.walk(source, onerror=lambda _e: None):
            # Prune OS junk dirs upfront
            dirnames[:] = [
                d for d in dirnames
                if d not in ("__MACOSX",) and not d.startswith("._")
            ]
            dp = Path(dirpath)
            for fname in filenames:
                if fname in (".DS_Store", "Thumbs.db", "desktop.ini") or fname.startswith("._"):
                    continue
                p = dp / fname
                try:
                    rel = p.relative_to(source).as_posix()
                except ValueError:
                    continue
                try:
                    size_bytes += p.stat().st_size
                except OSError:
                    try:
                        size_bytes += os.stat(_win_long_path(p)).st_size
                    except OSError:
                        pass
                low = rel.lower()
                if low in ("pack.mcmeta", "pack.png") or low.endswith("/pack.mcmeta") or low.endswith("/pack.png"):
                    try:
                        rel_entries[rel] = p.read_bytes()
                    except OSError:
                        try:
                            with open(_win_long_path(p), "rb") as rf:
                                rel_entries[rel] = rf.read()
                        except Exception as exc:
                            rel_entries[rel] = None
                            if low == "pack.mcmeta" or low.endswith("/pack.mcmeta"):
                                mcmeta_read_errors[low] = str(exc)
                else:
                    rel_entries[rel] = None
    else:
        raise ValueError(f"无法识别的材质包文件（仅支持 .zip 或文件夹）: {source}")

    # Detect nested root prefix (prioritize directories containing pack.mcmeta over bare assets/)
    prefix = ""
    has_root_mcmeta = any(k.lower() == "pack.mcmeta" for k in rel_entries)
    has_root_assets = any(k.lower().startswith("assets/") for k in rel_entries)
    if not has_root_mcmeta:
        candidates: list[tuple[int, int, str]] = []
        for k in rel_entries:
            low = k.lower()
            if low.endswith("/pack.mcmeta"):
                cand = k[: -len("pack.mcmeta")]
                candidates.append((0, cand.count("/"), cand))
            elif "/assets/" in low:
                idx = low.find("/assets/")
                cand = k[: idx + 1]
                candidates.append((1, cand.count("/"), cand))
        if has_root_assets:
            # Only unwrap if a depth-1 child actually contains BOTH pack.mcmeta and assets/
            nested_full = [
                c for c in candidates
                if c[0] == 0 and c[1] == 1 and any(rk.startswith(c[2]) and rk[len(c[2]):].lower().startswith("assets/") for rk in rel_entries)
            ]
            if nested_full:
                prefix = nested_full[0][2]
        elif candidates:
            candidates.sort(key=lambda c: (c[0], c[1]))
            prefix = candidates[0][2]

    is_nested = bool(prefix)
    if is_nested:
        warnings.append(f"检测到多余的嵌套根目录「{prefix.rstrip('/')}」，转换时将自动解包修复")

    stripped: dict[str, bytes | None] = {}
    for k, v in rel_entries.items():
        if prefix and k.startswith(prefix):
            stripped[k[len(prefix):]] = v
        elif not prefix:
            stripped[k] = v

    rel_paths = set(stripped.keys())
    low_map = {k.lower(): v for k, v in stripped.items()}

    mcmeta_raw = low_map.get("pack.mcmeta")
    mcmeta_err_key = (prefix + "pack.mcmeta").lower()
    has_mcmeta = mcmeta_raw is not None
    mcmeta_obj, mcmeta_repaired = _parse_mcmeta_bytes(mcmeta_raw)
    if not has_mcmeta:
        if mcmeta_err_key in mcmeta_read_errors:
            warnings.append(f"读取 pack.mcmeta 失败（{mcmeta_read_errors[mcmeta_err_key]}），转换时将尝试重新生成")
        else:
            warnings.append("缺少 pack.mcmeta 文件，转换时将自动生成标准配置")
    elif mcmeta_obj is None:
        warnings.append("pack.mcmeta JSON 语法存在错误，转换时将自动修复重建")
    elif mcmeta_repaired:
        warnings.append("pack.mcmeta 含非标准 JSON（注释/尾逗号/BOM），转换时将自动规范化")

    icon_url = _make_icon_data_url(low_map.get("pack.png"))

    description = ""
    if isinstance(mcmeta_obj, dict) and isinstance(mcmeta_obj.get("pack"), dict):
        description = strip_mc_formatting(mcmeta_obj["pack"].get("description", ""))

    low_paths = set(low_map.keys())
    texture_count = sum(1 for p in low_paths if p.endswith(".png") and "/textures/" in p)
    model_count = sum(1 for p in low_paths if p.endswith(".json") and ("/models/" in p or "/items/" in p))
    sound_count = sum(1 for p in low_paths if p.endswith(".ogg"))
    shader_count = sum(1 for p in low_paths if "/shaders/" in p or "/post_effect/" in p)
    has_optifine = any("/optifine/" in p for p in low_paths)
    has_mcpatcher = any("/mcpatcher/" in p for p in low_paths)
    has_shaders = shader_count > 0

    if has_shaders:
        warnings.append(f"包含 {shader_count} 个核心/后处理着色器文件，跨大版本时建议自动隔离不兼容着色器以确保游戏内成功加载")

    det_ver, confidence, evidence, declared_fmt = _detect_version_from_signals(rel_paths, mcmeta_obj)

    return PackInspection(
        path=str(source.resolve()),
        name=source.stem if is_zip else source.name,
        is_zip=is_zip,
        size_bytes=size_bytes,
        total_files=len(rel_paths),
        texture_count=texture_count,
        model_count=model_count,
        sound_count=sound_count,
        shader_count=shader_count,
        has_pack_mcmeta=has_mcmeta,
        has_optifine=has_optifine,
        has_mcpatcher=has_mcpatcher,
        has_shaders=has_shaders,
        is_nested_root=is_nested,
        nested_prefix=prefix.rstrip("/"),
        description=description,
        declared_format=declared_fmt,
        detected_version=det_ver.id,
        detected_group=det_ver.group,
        detection_confidence=confidence,
        evidence=evidence,
        warnings=warnings,
        icon_data_url=icon_url,
    )
