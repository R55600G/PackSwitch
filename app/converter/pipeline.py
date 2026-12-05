"""Complete bidirectional Minecraft Resource Pack conversion pipeline (1.7.2 – 26.4)."""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable

from ..env_isolation import WORK_DIR
from .detector import inspect_pack
from .image_ops import (
    convert_chests_1_15_backwards,
    convert_chests_1_15_forwards,
    convert_compass_clock_backwards,
    convert_compass_clock_forwards,
    convert_creative_tabs_1_19_3,
    convert_enchant_glint_1_15,
    convert_map_icons_1_13,
    convert_optifine_anim_to_sprites_1_20_2,
    convert_redstone_dust_1_9_backwards,
    convert_redstone_dust_1_9_forwards,
    convert_title_logo_1_20,
    convert_water_backwards_1_12,
    convert_water_forwards_1_13,
    create_offhand_slots_1_9,
    create_widget_sliders_1_19_4,
    patch_inventory_effect_1_18,
    reverse_slicer_26_2,
    run_clips_1_20_2,
    run_moon_phases_1_21_11,
    run_reverse_stitch,
    run_slicer_spec,
)
from .io_utils import (
    ILLEGAL_PATH_CHARS,
    cleanup_empty_dirs,
    copy_asset_with_mcmeta,
    extract_pack,
    merge_dirs,
    move_asset_with_mcmeta,
    package_pack,
    read_json_lenient,
    read_text_tolerant,
    rename_case_safe,
    rmtree_force,
    write_json_strict,
)
from .item_definitions import (
    downgrade_items_to_overrides_pre_1_21_4,
    migrate_overrides_to_items_1_21_4,
)
from .validator import ValidationReport, validate_pack
from .versions import (
    DATA_DIR,
    VersionInfo,
    build_pack_mcmeta_pack_section,
    resolve_version,
)

ProgressCallback = Callable[[int, int, str, str], None]

STANDARD_TEXTURE_DIRS = {
    "block", "blocks", "item", "items", "gui", "entity", "painting", "particle",
    "mob_effect", "colormap", "effect", "environment", "font", "map", "misc",
    "models", "trims", "palettes", "presets",
}

# Milestones where vanilla Minecraft core/post shader formats broke compatibility
SHADER_BREAK_ORDERS = (201, 236, 243, 246, 263)  # 1.17, 1.20.5, 1.21.2, 1.21.6, 26.3


@lru_cache(maxsize=16)
def _load_data(filename: str) -> Any:
    return json.loads((DATA_DIR / filename).read_text(encoding="utf-8"))


@dataclass
class ConversionOptions:
    from_version: str = "auto"  # "auto" or explicit version string like "1.8.9"
    to_version: str = "26.3"
    output_as_folder: bool = False
    shader_policy: str = "auto"  # "auto" | "keep" | "remove"
    gui_light: str = "none"      # "none" | "front" | "side"
    skip_empty_sprites: bool = True
    sanitize_json: bool = True
    description_override: str | None = None


@dataclass
class ConversionResult:
    success: bool
    source_path: str
    output_path: str
    from_version: str
    to_version: str
    direction: str  # "upgrade" | "downgrade" | "normalize"
    elapsed_ms: int
    steps_log: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    validation: dict[str, Any] | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "source_path": self.source_path,
            "output_path": self.output_path,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "direction": self.direction,
            "elapsed_ms": self.elapsed_ms,
            "steps_log": self.steps_log,
            "notes": self.notes,
            "warnings": self.warnings,
            "validation": self.validation,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# Helpers for renaming, models, blockstates, lang, optifine, shaders, atlases
# ---------------------------------------------------------------------------

def _crossed(a: VersionInfo, b: VersionInfo, threshold: int) -> bool:
    """True if upgrading from < threshold to >= threshold."""
    return a.order < threshold <= b.order


def _crossed_down(a: VersionInfo, b: VersionInfo, threshold: int) -> bool:
    """True if downgrading from >= threshold to < threshold."""
    return a.order >= threshold > b.order


def _sanitize_resource_segment(seg: str) -> str:
    """Sanitize a single file/folder name to legal Minecraft 1.11+ ResourceLocation characters."""
    s = seg.lower().replace(" ", "_").replace("(", "").replace(")", "")
    return re.sub(r"[^a-z0-9._\-]", "_", s)


def _rewrite_optifine_path_ref(
    raw_val: str,
    b13: dict[str, str],
    i13: dict[str, str],
    apply_1_13_renames: bool = True,
) -> str:
    """Sanitize & migrate an OptiFine/MCPatcher .properties file path reference for >= 1.13."""
    val = raw_val.strip().replace("\\", "/")
    if not val:
        return raw_val

    ns = ""
    rest = val
    if ":" in rest and not rest.startswith(("./", "~/")):
        cand_ns, cand_rest = rest.split(":", 1)
        if cand_ns.lower() == "minecraft":
            ns = "minecraft:"
            rest = cand_rest
        elif "/" not in cand_ns:
            # Non-minecraft custom namespace: leave untouched
            return raw_val

    prefix = ""
    if rest.startswith("./"):
        prefix = "./"
        rest = rest[2:]
    elif rest.startswith("~/"):
        prefix = "~/"
        rest = rest[2:]
    elif rest.startswith("/"):
        prefix = "/"
        rest = rest[1:]

    # Migrate mcpatcher/ -> optifine/ anywhere in path segments
    parts = [p for p in rest.split("/") if p]
    new_parts: list[str] = []
    for seg in parts:
        if seg in (".", ".."):
            new_parts.append(seg)
        elif seg.lower() == "mcpatcher":
            new_parts.append("optifine")
        else:
            new_parts.append(_sanitize_resource_segment(seg))

    rebuilt = "/".join(new_parts)

    # Apply 1.13 textures/blocks -> textures/block and textures/items -> textures/item renames
    if apply_1_13_renames or "textures/blocks/" in rebuilt or "textures/items/" in rebuilt:
        for old_dir, new_dir, rmap in (
            ("textures/blocks/", "textures/block/", b13),
            ("textures/items/", "textures/item/", i13),
        ):
            idx = rebuilt.find(old_dir)
            if idx != -1:
                head = rebuilt[:idx]
                tail = rebuilt[idx + len(old_dir):]
                if "/" not in tail:
                    base, dot, ext = tail.partition(".")
                    tail = rmap.get(base, base) + (dot + ext if dot else "")
                rebuilt = head + new_dir + tail
                break

    return f"{ns}{prefix}{rebuilt}"


def _sanitize_filenames_lowercase(pack_root: Path, preserve_legacy_lang: bool = False) -> int:
    """Enforce legal lowercase ResourceLocation paths (1.11+) safely on Windows NTFS."""
    assets = pack_root / "assets"
    if not assets.is_dir():
        return 0
    changed = 0
    # Walk bottom-up so children rename before parent folders
    for dirpath, dirnames, filenames in os.walk(assets, topdown=False):
        p = Path(dirpath)
        rel_dir = p.relative_to(assets).as_posix().lower()
        is_lang_dir = rel_dir.endswith("/lang")

        for fname in filenames:
            if preserve_legacy_lang and is_lang_dir and fname.lower().endswith(".lang"):
                continue
            new_name = _sanitize_resource_segment(fname)
            if new_name != fname:
                if rename_case_safe(p / fname, p / new_name):
                    changed += 1

        for dname in dirnames:
            new_dname = _sanitize_resource_segment(dname)
            if new_dname != dname:
                if rename_case_safe(p / dname, p / new_dname):
                    changed += 1

    return changed


def _rename_in_dir(
    directory: Path,
    mapping: dict[str, str],
    extensions: tuple[str, ...],
    ordered_first: tuple[str, ...] = (),
) -> int:
    """Rename stems in directory using mapping, respecting cyclic ordering when required."""
    if not directory.is_dir():
        return 0
    renamed = 0
    handled: set[str] = set()

    def _do_one(old_stem: str, new_stem: str) -> None:
        nonlocal renamed
        if not new_stem or new_stem == old_stem:
            return
        for ext in extensions:
            src = directory / (old_stem + ext)
            if src.is_file():
                dst = directory / (new_stem + ext)
                if rename_case_safe(src, dst):
                    renamed += 1

    for stem in ordered_first:
        if stem in mapping:
            _do_one(stem, mapping[stem])
            handled.add(stem)

    for file_path in list(directory.iterdir()):
        if not file_path.is_file():
            continue
        name = file_path.name
        for ext in extensions:
            if name.endswith(ext):
                stem = name[: -len(ext)]
                if stem in handled:
                    break
                new_stem = mapping.get(stem)
                if new_stem and new_stem != stem:
                    dst = directory / (new_stem + ext)
                    if rename_case_safe(file_path, dst):
                        renamed += 1
                break
    return renamed


def _rename_entities_scoped(entity_dir: Path, mapping: dict[str, str], forwards: bool) -> int:
    """Apply 1.13 entity texture renames scoped strictly to their exact subdirectories.

    Prevents llama decor_* or boat_* mappings from ever corrupting bed/ or signs/ textures!
    """
    if not entity_dir.is_dir():
        return 0
    count = 0
    decor_map = {k: v for k, v in mapping.items() if k.startswith("decor_") or v.startswith("decor_")}
    boat_map = {k: v for k, v in mapping.items() if k.startswith("boat_") or v.startswith("boat_")}
    general_map = {k: v for k, v in mapping.items() if k not in decor_map and k not in boat_map}

    if (entity_dir / "llama" / "decor").is_dir():
        count += _rename_in_dir(entity_dir / "llama" / "decor", decor_map, (".png", ".png.mcmeta"))
    if (entity_dir / "boat").is_dir():
        count += _rename_in_dir(entity_dir / "boat", boat_map, (".png", ".png.mcmeta"))

    # General entity renames (endercrystal, snowman, fangs)
    count += _rename_in_dir(entity_dir, general_map, (".png", ".png.mcmeta"))
    for sub in ("end_crystal", "endercrystal", "illager"):
        if (entity_dir / sub).is_dir():
            count += _rename_in_dir(entity_dir / sub, general_map, (".png", ".png.mcmeta"))
    return count


def _apply_name_renames_forwards(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo) -> int:
    """Apply all directory and file renames across 1.7 -> 26.4."""
    mc = pack_root / "assets" / "minecraft"
    if not mc.is_dir():
        return 0
    data = _load_data("renames_forwards.json")
    blocks_map = data["blocks"]
    items_map = data["items"]
    entities_map = data["entities"]["*"]

    count = 0
    models = mc / "models"
    textures = mc / "textures"
    blockstates = mc / "blockstates"

    # 1.13 The Flattening
    if _crossed(src_v, dst_v, 160):
        # Folder renames
        for base_dir in (models, textures):
            if (base_dir / "blocks").is_dir():
                rename_case_safe(base_dir / "blocks", base_dir / "block")
                count += 1
            if (base_dir / "items").is_dir():
                rename_case_safe(base_dir / "items", base_dir / "item")
                count += 1

        # Cyclic grass ordering: grass -> grass_block, tall_grass -> grass, double_grass -> tall_grass
        grass_order = ("grass", "tall_grass", "double_grass")
        b13 = blocks_map["1_13"]
        i13 = items_map["1_13"]

        # snow_layer.json -> snow.json (models/blockstates only)
        for d in (models / "block", blockstates):
            if (d / "snow_layer.json").is_file():
                rename_case_safe(d / "snow_layer.json", d / "snow.json")
                count += 1

        count += _rename_in_dir(models / "block", b13, (".json",), grass_order)
        count += _rename_in_dir(models / "item", i13, (".json",))
        count += _rename_in_dir(blockstates, b13, (".json",), grass_order)
        count += _rename_in_dir(textures / "block", b13, (".png", ".png.mcmeta"), grass_order)
        count += _rename_in_dir(textures / "item", i13, (".png", ".png.mcmeta"))

        # End crystal & entities
        ent = textures / "entity"
        if (ent / "endercrystal").is_dir():
            rename_case_safe(ent / "endercrystal", ent / "end_crystal")
            count += 1
        count += _rename_entities_scoped(ent, entities_map, forwards=True)

    # 1.14 renames + dye split (fixing RPC's 'iem' and models/.png bugs!)
    if _crossed(src_v, dst_v, 170):
        b14 = blocks_map["1_14"]
        i14 = items_map["1_14"]
        count += _rename_in_dir(models / "block", b14, (".json",))
        count += _rename_in_dir(textures / "block", b14, (".png", ".png.mcmeta"))

        # Dye split: keep ink_sac/lapis_lazuli/cocoa_beans/bone_meal AND copy to new *_dye!
        dye_copies = [
            ("ink_sac", "black_dye"),
            ("lapis_lazuli", "blue_dye"),
            ("cocoa_beans", "brown_dye"),
            ("bone_meal", "white_dye"),
        ]
        # Rename other dyes (rose_red -> red_dye, cactus_green -> green_dye, etc.)
        i14_non_split = {k: v for k, v in i14.items() if k not in {a for a, _ in dye_copies}}
        count += _rename_in_dir(models / "item", i14_non_split, (".json",))
        count += _rename_in_dir(textures / "item", i14_non_split, (".png", ".png.mcmeta"))
        for orig, dye in dye_copies:
            if copy_asset_with_mcmeta(textures / "item" / f"{orig}.png", textures / "item" / f"{dye}.png"):
                count += 1
            if copy_asset_with_mcmeta(models / "item" / f"{orig}.json", models / "item" / f"{dye}.json"):
                count += 1

    # 1.15 iron_golem folder move + enchant glint colorization (MUST happen before 1.19.4 glint split!)
    if _crossed(src_v, dst_v, 182):
        ent = textures / "entity"
        if (ent / "iron_golem.png").is_file():
            if move_asset_with_mcmeta(ent / "iron_golem.png", ent / "iron_golem" / "iron_golem.png"):
                count += 1
        convert_enchant_glint_1_15(pack_root, forwards=True)

    # 1.17 renames + squid folder move
    if _crossed(src_v, dst_v, 201):
        b17 = blocks_map["1_17"]
        i17 = items_map["1_17"]
        count += _rename_in_dir(textures / "block", b17, (".png", ".png.mcmeta"))
        count += _rename_in_dir(textures / "item", i17, (".png", ".png.mcmeta"))
        count += _rename_in_dir(models / "block", b17, (".json",))
        count += _rename_in_dir(models / "item", i17, (".json",))
        count += _rename_in_dir(blockstates, b17, (".json",))
        ent = textures / "entity"
        if (ent / "squid.png").is_file():
            if move_asset_with_mcmeta(ent / "squid.png", ent / "squid" / "squid.png"):
                count += 1

    # 1.19 door model renames
    if _crossed(src_v, dst_v, 222):
        b19 = blocks_map["1_19"]
        count += _rename_in_dir(models / "block", b19, (".json",))
        count += _rename_in_dir(textures / "block", b19, (".png", ".png.mcmeta"))

    # 1.19.4 enchanted_item_glint -> enchanted_glint_entity + enchanted_glint_item
    if _crossed(src_v, dst_v, 224):
        misc = textures / "misc"
        old_glint = misc / "enchanted_item_glint.png"
        if old_glint.is_file():
            copy_asset_with_mcmeta(old_glint, misc / "enchanted_glint_entity.png", overwrite=True)
            copy_asset_with_mcmeta(old_glint, misc / "enchanted_glint_item.png", overwrite=True)
            old_glint.unlink(missing_ok=True)
            (misc / "enchanted_item_glint.png.mcmeta").unlink(missing_ok=True)
            count += 2

    # 1.20.3 grass -> short_grass
    if _crossed(src_v, dst_v, 234):
        b203 = blocks_map["1_20_3"]
        i203 = items_map["1_20_3"]
        count += _rename_in_dir(textures / "block", b203, (".png", ".png.mcmeta"))
        count += _rename_in_dir(textures / "item", i203, (".png", ".png.mcmeta"))
        count += _rename_in_dir(models / "block", b203, (".json",))
        count += _rename_in_dir(models / "item", i203, (".json",))
        count += _rename_in_dir(blockstates, b203, (".json",))

    # 1.20.5 scute -> turtle_scute (models)
    if _crossed(src_v, dst_v, 236):
        count += _rename_in_dir(models / "item", items_map["1_20_5"], (".json",))

    # 1.21.4 broken_elytra -> elytra_broken (models)
    if _crossed(src_v, dst_v, 244):
        count += _rename_in_dir(models / "item", items_map["1_21_4"], (".json",))

    # 1.21.5 creaking_heart_active -> awake
    if _crossed(src_v, dst_v, 245):
        count += _rename_in_dir(models / "block", blocks_map["1_21_5"], (".json",))

    # 1.21.9 chain -> iron_chain
    if _crossed(src_v, dst_v, 250):
        count += _rename_in_dir(models / "block", blocks_map["1_21_9"], (".json",))
        count += _rename_in_dir(models / "item", items_map["1_21_9"], (".json",))
        count += _rename_in_dir(blockstates, blocks_map["1_21_9"], (".json",))
        count += _rename_in_dir(mc / "items", items_map["1_21_9"], (".json",))

    return count


def _apply_modern_asset_moves_forwards(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo) -> int:
    """Apply 1.20.5 -> 26.4 exact SHA-verified modern asset moves (run AFTER slicers)."""
    count = 0
    modern_milestones = _load_data("asset_moves_modern.json")
    for milestone in modern_milestones:
        if _crossed(src_v, dst_v, milestone["order"]):
            for rel_src, rel_dst in milestone["moves"]:
                p_src = pack_root / rel_src
                p_dst = pack_root / rel_dst
                if p_src.is_file():
                    if move_asset_with_mcmeta(p_src, p_dst):
                        count += 1
    return count


def _apply_modern_asset_moves_backwards(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo) -> int:
    """Reverse 26.4 -> 1.20.5 SHA-verified modern asset moves (run BEFORE reverse slicers)."""
    count = 0
    modern_milestones = _load_data("asset_moves_modern.json")
    for milestone in reversed(modern_milestones):
        if _crossed_down(src_v, dst_v, milestone["order"]):
            for rel_old, rel_new in milestone["moves"]:
                p_new = pack_root / rel_new
                p_old = pack_root / rel_old
                if p_new.is_file():
                    if move_asset_with_mcmeta(p_new, p_old):
                        count += 1
    return count


def _apply_name_renames_backwards(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo) -> int:
    """Apply reverse directory and file renames across 26.4 -> 1.7 (modern moves handled separately)."""
    mc = pack_root / "assets" / "minecraft"
    if not mc.is_dir():
        return 0
    data = _load_data("renames_backwards.json")
    blocks_map = data["blocks"]
    items_map = data["items"]
    entities_map = data["entities"]["*"]

    count = 0
    models = mc / "models"
    textures = mc / "textures"
    blockstates = mc / "blockstates"

    # Reverse 1.21.9 iron_chain -> chain (including items/ definitions!)
    if _crossed_down(src_v, dst_v, 250):
        count += _rename_in_dir(models / "block", blocks_map["1_21_9"], (".json",))
        count += _rename_in_dir(models / "item", items_map["1_21_9"], (".json",))
        count += _rename_in_dir(blockstates, blocks_map["1_21_9"], (".json",))
        count += _rename_in_dir(mc / "items", items_map["1_21_9"], (".json",))

    # Reverse 1.21.5 creaking_heart_awake -> active
    if _crossed_down(src_v, dst_v, 245):
        count += _rename_in_dir(models / "block", blocks_map["1_21_5"], (".json",))

    # Downgrade 1.21.4+ assets/*/items/*.json back into models/item/*.json overrides
    # BEFORE pre-1.21.4 model renames change filenames (e.g. turtle_scute -> scute, short_grass -> grass)
    if _crossed_down(src_v, dst_v, 244):
        downgrade_items_to_overrides_pre_1_21_4(pack_root)

    # Reverse 1.21.4 elytra_broken -> broken_elytra
    if _crossed_down(src_v, dst_v, 244):
        count += _rename_in_dir(models / "item", items_map["1_21_4"], (".json",))

    # Reverse 1.20.5 turtle_scute -> scute
    if _crossed_down(src_v, dst_v, 236):
        count += _rename_in_dir(models / "item", items_map["1_20_5"], (".json",))

    # Reverse 1.20.3 short_grass -> grass
    if _crossed_down(src_v, dst_v, 234):
        b203 = blocks_map.get("1_20_3", {"short_grass": "grass"})
        i203 = items_map.get("1_20_3", {"short_grass": "grass"})
        count += _rename_in_dir(textures / "block", b203, (".png", ".png.mcmeta"))
        count += _rename_in_dir(textures / "item", i203, (".png", ".png.mcmeta"))
        count += _rename_in_dir(models / "block", b203, (".json",))
        count += _rename_in_dir(models / "item", i203, (".json",))
        count += _rename_in_dir(blockstates, b203, (".json",))

    # Reverse 1.19.4 enchanted_glint_item/entity -> enchanted_item_glint & remove 1.19.4-only slider.png
    if _crossed_down(src_v, dst_v, 224):
        misc = textures / "misc"
        for cand in ("enchanted_glint_item.png", "enchanted_glint_entity.png", "enchanted_glint_armor.png"):
            p = misc / cand
            if p.is_file():
                move_asset_with_mcmeta(p, misc / "enchanted_item_glint.png", overwrite=False)
                p.unlink(missing_ok=True)
                (misc / f"{cand}.mcmeta").unlink(missing_ok=True)
                count += 1
        slider = textures / "gui" / "slider.png"
        if slider.is_file():
            slider.unlink(missing_ok=True)
            (textures / "gui" / "slider.png.mcmeta").unlink(missing_ok=True)
            count += 1

    # Reverse 1.19 doors
    if _crossed_down(src_v, dst_v, 222):
        b19 = blocks_map.get("1_19", {})
        count += _rename_in_dir(models / "block", b19, (".json",))
        count += _rename_in_dir(textures / "block", b19, (".png", ".png.mcmeta"))

    # Reverse 1.17 dirt_path -> grass_path + squid
    if _crossed_down(src_v, dst_v, 201):
        b17 = blocks_map.get("1_17", {})
        i17 = items_map.get("1_17", {})
        count += _rename_in_dir(textures / "block", b17, (".png", ".png.mcmeta"))
        count += _rename_in_dir(textures / "item", i17, (".png", ".png.mcmeta"))
        count += _rename_in_dir(models / "block", b17, (".json",))
        count += _rename_in_dir(models / "item", i17, (".json",))
        count += _rename_in_dir(blockstates, b17, (".json",))
        ent = textures / "entity"
        if (ent / "squid" / "squid.png").is_file():
            move_asset_with_mcmeta(ent / "squid" / "squid.png", ent / "squid.png")
            count += 1

    # Reverse 1.15 iron_golem
    if _crossed_down(src_v, dst_v, 182):
        ent = textures / "entity"
        if (ent / "iron_golem" / "iron_golem.png").is_file():
            move_asset_with_mcmeta(ent / "iron_golem" / "iron_golem.png", ent / "iron_golem.png")
            count += 1

    # Reverse 1.14 renames
    if _crossed_down(src_v, dst_v, 170):
        b14 = blocks_map.get("1_14", {})
        i14 = items_map.get("1_14", {})
        count += _rename_in_dir(textures / "block", b14, (".png", ".png.mcmeta"))
        count += _rename_in_dir(textures / "item", i14, (".png", ".png.mcmeta"))
        count += _rename_in_dir(models / "block", b14, (".json",))
        count += _rename_in_dir(models / "item", i14, (".json",))

        # Reverse 1.13 The Flattening
    if _crossed_down(src_v, dst_v, 160):
        b13 = blocks_map.get("1_13", {})
        i13 = items_map.get("1_13", {})
        # Texture-only legacy item names must not rename models/item/<id>.json (e.g. bow.json stays bow.json in 1.8-1.12)
        texture_only_items = {
            "bow", "fishing_rod", "golden_apple", "golden_carrot", "beef", "cooked_beef",
            "chicken", "cooked_chicken", "porkchop", "cooked_porkchop", "mutton", "cooked_mutton",
            "rabbit", "cooked_rabbit", "bucket", "water_bucket", "lava_bucket", "milk_bucket",
            "book", "enchanted_book", "writable_book", "written_book", "glass_bottle", "potion",
            "splash_potion", "lingering_potion", "wheat_seeds", "melon_seeds", "pumpkin_seeds",
            "baked_potato", "poisonous_potato", "fermented_spider_eye", "chest_minecart",
            "command_block_minecart", "furnace_minecart", "hopper_minecart", "minecart", "tnt_minecart",
        }
        i13_models = {k: v for k, v in i13.items() if k not in texture_only_items}
        # Reverse cyclic grass order: tall_grass -> double_grass, grass -> tall_grass, grass_block -> grass
        rev_grass = ("tall_grass", "grass", "grass_block")
        count += _rename_in_dir(models / "block", b13, (".json",), rev_grass)
        count += _rename_in_dir(models / "item", i13_models, (".json",))
        count += _rename_in_dir(blockstates, b13, (".json",), rev_grass)
        count += _rename_in_dir(textures / "block", b13, (".png", ".png.mcmeta"), rev_grass)
        count += _rename_in_dir(textures / "item", i13, (".png", ".png.mcmeta"))

        for d in (models / "block", blockstates):
            if (d / "snow.json").is_file():
                rename_case_safe(d / "snow.json", d / "snow_layer.json")
                count += 1

        # NOTE: In MC 1.8-1.12, ONLY textures/ uses plural blocks/items; models/ ALWAYS uses singular block/item!
        if (textures / "block").is_dir():
            rename_case_safe(textures / "block", textures / "blocks")
            count += 1
        if (textures / "item").is_dir():
            rename_case_safe(textures / "item", textures / "items")
            count += 1

        ent = textures / "entity"
        if (ent / "end_crystal").is_dir():
            rename_case_safe(ent / "end_crystal", ent / "endercrystal")
            count += 1
        count += _rename_entities_scoped(ent, entities_map, forwards=False)

    return count


def _remap_texture_or_model_ref(
    ref: str,
    src_v: VersionInfo,
    dst_v: VersionInfo,
    forwards: bool,
    fwd_data: dict[str, Any],
    bwd_data: dict[str, Any],
) -> str:
    """Remap a texture or parent model identifier across version milestones."""
    if not isinstance(ref, str) or not ref or ref.startswith("#"):
        return ref

    # Preserve non-minecraft namespaces (e.g. custom mod namespaces)
    ns = ""
    path = ref
    if ":" in ref:
        ns, path = ref.split(":", 1)
        if ns != "minecraft":
            return ref

    path = path.strip().lower().replace(" ", "_").replace("(", "").replace(")", "")

    if forwards:
        bmap = fwd_data["blocks"]
        imap = fwd_data["items"]
        if _crossed(src_v, dst_v, 160):
            if path.startswith("blocks/"):
                stem = path[len("blocks/"):]
                path = "block/" + bmap["1_13"].get(stem, stem)
            elif path.startswith("items/"):
                stem = path[len("items/"):]
                path = "item/" + imap["1_13"].get(stem, stem)
            elif path.startswith("block/"):
                stem = path[len("block/"):]
                path = "block/" + bmap["1_13"].get(stem, stem)
            elif path.startswith("item/"):
                stem = path[len("item/"):]
                path = "item/" + imap["1_13"].get(stem, stem)
        for threshold, key in (
            (170, "1_14"), (201, "1_17"), (222, "1_19"), (234, "1_20_3"),
            (236, "1_20_5"), (244, "1_21_4"), (245, "1_21_5"), (250, "1_21_9"), (262, "26_2"),
        ):
            if _crossed(src_v, dst_v, threshold):
                if path.startswith("block/") and key in bmap:
                    stem = path[len("block/"):]
                    path = "block/" + bmap[key].get(stem, stem)
                elif path.startswith("item/") and key in imap:
                    stem = path[len("item/"):]
                    path = "item/" + imap[key].get(stem, stem)
        if _crossed(src_v, dst_v, 223) and not ns and not path.startswith("builtin/"):
            ns = "minecraft"
    else:
        bmap = bwd_data["blocks"]
        imap = bwd_data["items"]
        for threshold, key in (
            (262, "26_2"), (250, "1_21_9"), (245, "1_21_5"), (244, "1_21_4"),
            (236, "1_20_5"), (234, "1_20_3"), (222, "1_19"), (201, "1_17"), (170, "1_14"),
        ):
            if _crossed_down(src_v, dst_v, threshold):
                if path.startswith("block/") and key in bmap:
                    stem = path[len("block/"):]
                    path = "block/" + bmap[key].get(stem, stem)
                elif path.startswith("item/") and key in imap:
                    stem = path[len("item/"):]
                    path = "item/" + imap[key].get(stem, stem)
        if _crossed_down(src_v, dst_v, 160):
            if path.startswith("block/"):
                stem = path[len("block/"):]
                path = "blocks/" + bmap["1_13"].get(stem, stem)
            elif path.startswith("item/"):
                stem = path[len("item/"):]
                path = "items/" + imap["1_13"].get(stem, stem)
        if _crossed_down(src_v, dst_v, 223) and ns == "minecraft":
            ns = ""

    return f"{ns}:{path}" if ns else path


def _update_display_1_8_to_1_9(display: dict[str, Any]) -> dict[str, Any]:
    """Convert 1.8 display transforms (firstperson/thirdperson) to 1.9+ righthand/lefthand."""
    defaults = _load_data("display_defaults.json")
    out = dict(display)

    def _left_hand(obj: dict[str, Any]) -> dict[str, Any]:
        c = dict(obj)
        if isinstance(c.get("rotation"), list) and len(c["rotation"]) == 3:
            r = c["rotation"]
            c["rotation"] = [r[0], -r[1], -r[2]]
        return c

    if "firstperson" in out and isinstance(out["firstperson"], dict):
        fp = dict(out.pop("firstperson"))
        if isinstance(fp.get("rotation"), list) and len(fp["rotation"]) == 3:
            r = fp["rotation"]
            fp["rotation"] = [r[0], r[1] + 45, r[2]]
        if isinstance(fp.get("translation"), list) and len(fp["translation"]) == 3:
            t = fp["translation"]
            fp["translation"] = [
                round((t[0] - 0) * 0.4 + 1.13, 4),
                round((t[1] - 4) * 0.4 + 3.2, 4),
                round((t[2] - 2) * 0.4 + 1.13, 4),
            ]
        if isinstance(fp.get("scale"), list) and len(fp["scale"]) == 3:
            s = fp["scale"]
            fp["scale"] = [round(s[0] * 0.4, 4), round(s[1] * 0.4, 4), round(s[2] * 0.4, 4)]
        out["firstperson_righthand"] = fp
    elif "firstperson_righthand" not in out:
        out["firstperson_righthand"] = dict(defaults["firstperson_righthand"])

    if "firstperson_lefthand" not in out:
        out["firstperson_lefthand"] = _left_hand(out["firstperson_righthand"])

    if "thirdperson" in out and isinstance(out["thirdperson"], dict):
        tp = dict(out.pop("thirdperson"))
        if isinstance(tp.get("rotation"), list) and len(tp["rotation"]) == 3:
            r = tp["rotation"]
            tp["rotation"] = [r[0], -r[1], -r[2] + 20]
        if isinstance(tp.get("translation"), list) and len(tp["translation"]) == 3:
            t = tp["translation"]
            tp["translation"] = [t[0], round(t[1] + 2.75, 4), round(-t[2] - 3, 4)]
        out["thirdperson_righthand"] = tp
    elif "thirdperson_righthand" not in out:
        out["thirdperson_righthand"] = dict(defaults["thirdperson_righthand"])

    if "thirdperson_lefthand" not in out:
        out["thirdperson_lefthand"] = _left_hand(out["thirdperson_righthand"])

    for k in ("ground", "head"):
        if k not in out:
            out[k] = dict(defaults[k])
    return out


def _convert_models(
    pack_root: Path,
    src_v: VersionInfo,
    dst_v: VersionInfo,
    forwards: bool,
    gui_light: str = "none",
) -> int:
    """Update all model JSONs (textures, parent, display, overrides, gui_light)."""
    models_root = pack_root / "assets" / "minecraft" / "models"
    if not models_root.is_dir():
        return 0
    fwd_data = _load_data("renames_forwards.json")
    bwd_data = _load_data("renames_backwards.json")
    updated = 0

    for model_file in models_root.rglob("*.json"):
        data, was_repaired, err = read_json_lenient(model_file)
        if err or not isinstance(data, dict):
            continue
        changed = was_repaired

        # Parent
        if isinstance(data.get("parent"), str):
            new_parent = _remap_texture_or_model_ref(
                data["parent"], src_v, dst_v, forwards, fwd_data, bwd_data
            )
            # For parent in models, preserve singular block/item folder even pre-1.13!
            if not forwards and _crossed_down(src_v, dst_v, 160):
                if new_parent.startswith("blocks/"):
                    new_parent = "block/" + new_parent[len("blocks/"):]
                elif new_parent.startswith("items/"):
                    new_parent = "item/" + new_parent[len("items/"):]
            if new_parent != data["parent"]:
                data["parent"] = new_parent
                changed = True

        # Textures
        if isinstance(data.get("textures"), dict):
            folder_hint = model_file.parent.name  # "block" or "item"
            new_tex = {}
            for k, v in data["textures"].items():
                if isinstance(v, str):
                    val = v
                    if forwards and _crossed(src_v, dst_v, 120) and k == "layer0":
                        if "/" not in val and not val.startswith("#"):
                            val = f"{folder_hint}/{val}"
                    val = _remap_texture_or_model_ref(val, src_v, dst_v, forwards, fwd_data, bwd_data)
                    if val != v:
                        changed = True
                    new_tex[k] = val
                else:
                    new_tex[k] = v
            data["textures"] = new_tex

        # Display 1.8 -> 1.9+
        if forwards and _crossed(src_v, dst_v, 120) and isinstance(data.get("display"), dict):
            if "firstperson" in data["display"] or "thirdperson" in data["display"]:
                data["display"] = _update_display_1_8_to_1_9(data["display"])
                changed = True

        # Optional gui_light for >= 1.15.2
        if forwards and dst_v.order >= 182 and gui_light in ("front", "side") and "gui_light" not in data:
            data["gui_light"] = gui_light
            changed = True
        elif not forwards and dst_v.order < 182 and "gui_light" in data:
            data.pop("gui_light", None)
            changed = True

        # Clean override model references
        if isinstance(data.get("overrides"), list):
            for ov in data["overrides"]:
                if isinstance(ov, dict) and isinstance(ov.get("model"), str):
                    nm = _remap_texture_or_model_ref(ov["model"], src_v, dst_v, forwards, fwd_data, bwd_data)
                    if not forwards and _crossed_down(src_v, dst_v, 160):
                        if nm.startswith("blocks/"):
                            nm = "block/" + nm[len("blocks/"):]
                        elif nm.startswith("items/"):
                            nm = "item/" + nm[len("items/"):]
                    if nm != ov["model"]:
                        ov["model"] = nm
                        changed = True

        if changed:
            write_json_strict(model_file, data)
            updated += 1

    return updated


def _convert_blockstates(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo, forwards: bool) -> int:
    """Update blockstate JSONs (normal <-> '', model paths, block renames)."""
    bs_dir = pack_root / "assets" / "minecraft" / "blockstates"
    if not bs_dir.is_dir():
        return 0
    fwd_data = _load_data("renames_forwards.json")
    bwd_data = _load_data("renames_backwards.json")
    updated = 0

    def _fix_model_obj(obj: dict[str, Any]) -> bool:
        m = obj.get("model")
        if not isinstance(m, str):
            return False
        new_m = m
        if forwards and _crossed(src_v, dst_v, 120):
            if not new_m.startswith(("block/", "minecraft:block/")) and ":" not in new_m:
                new_m = "block/" + new_m
        new_m = _remap_texture_or_model_ref(new_m, src_v, dst_v, forwards, fwd_data, bwd_data)
        if not forwards and _crossed_down(src_v, dst_v, 160):
            if new_m.startswith("blocks/"):
                new_m = "block/" + new_m[len("blocks/"):]
            if dst_v.order <= 119 and new_m.startswith("block/"):
                new_m = new_m[len("block/"):]
        if new_m != m:
            obj["model"] = new_m
            return True
        return False

    def _walk_entry(val: Any) -> bool:
        ch = False
        if isinstance(val, dict):
            if _fix_model_obj(val):
                ch = True
            if "apply" in val and _walk_entry(val["apply"]):
                ch = True
        elif isinstance(val, list):
            for el in val:
                if _walk_entry(el):
                    ch = True
        return ch

    for bs_file in bs_dir.glob("*.json"):
        data, was_repaired, err = read_json_lenient(bs_file)
        if err or not isinstance(data, dict):
            continue
        changed = was_repaired

        if isinstance(data.get("variants"), dict):
            variants = data["variants"]
            if forwards and _crossed(src_v, dst_v, 160) and "normal" in variants and "" not in variants:
                variants[""] = variants.pop("normal")
                changed = True
            elif not forwards and _crossed_down(src_v, dst_v, 160) and "" in variants and "normal" not in variants:
                variants["normal"] = variants.pop("")
                changed = True
            for v in variants.values():
                if _walk_entry(v):
                    changed = True

        if isinstance(data.get("multipart"), list):
            for part in data["multipart"]:
                if _walk_entry(part):
                    changed = True

        if changed:
            write_json_strict(bs_file, data)
            updated += 1

    return updated


def _convert_lang_files(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo, forwards: bool) -> int:
    """Convert language files between .lang (<=1.12) and .json (>=1.13) + casing for <=1.10."""
    lang_dir = pack_root / "assets" / "minecraft" / "lang"
    if not lang_dir.is_dir():
        return 0
    mappings = _load_data("lang_mappings.json")
    converted = 0

    if forwards and _crossed(src_v, dst_v, 160):
        m13 = mappings["forwards"].get("1_13", {})
        m14 = mappings["forwards"].get("1_14", {}) if dst_v.order >= 170 else {}
        for lf in list(lang_dir.glob("*.lang")):
            text = read_text_tolerant(lf)
            out: dict[str, str] = {}
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                k, v = stripped.split("=", 1)
                k = k.strip()
                k = m13.get(k, k)
                if m14:
                    k = m14.get(k, k)
                out[k] = v
            out_name = lf.stem.lower() + ".json"
            write_json_strict(lang_dir / out_name, out)
            lf.unlink(missing_ok=True)
            converted += 1

    elif not forwards and _crossed_down(src_v, dst_v, 160):
        m13_bwd = mappings["backwards"].get("1_13", {})
        m14_bwd = mappings["backwards"].get("1_14", {}) if src_v.order >= 170 else {}
        for jf in list(lang_dir.glob("*.json")):
            data, _, err = read_json_lenient(jf)
            if err or not isinstance(data, dict):
                continue
            lines = []
            for k, v in data.items():
                if not isinstance(v, str):
                    continue
                nk = m14_bwd.get(k, k) if m14_bwd else k
                nk = m13_bwd.get(nk, nk)
                lines.append(f"{nk}={v}")
            stem = jf.stem.lower()
            if dst_v.order <= 132 and "_" in stem:
                # 1.7 - 1.10 requires en_US.lang / zh_CN.lang casing
                a, b = stem.split("_", 1)
                stem = f"{a}_{b.upper()}"
            (lang_dir / f"{stem}.lang").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
            jf.unlink(missing_ok=True)
            converted += 1

    elif not forwards and dst_v.order <= 132:
        # 1.11-1.12 -> 1.7-1.10: restore en_US.lang casing
        for lf in list(lang_dir.glob("*.lang")):
            stem = lf.stem
            if "_" in stem:
                a, b = stem.split("_", 1)
                target_name = f"{a.lower()}_{b.upper()}.lang"
                if lf.name != target_name:
                    rename_case_safe(lf, lang_dir / target_name)
                    converted += 1

    return converted


def _convert_optifine_mcpatcher(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo, forwards: bool) -> int:
    """Migrate mcpatcher <-> optifine folders and sanitize .properties paths (sky/anim/cit)."""
    mc = pack_root / "assets" / "minecraft"
    if not mc.is_dir():
        return 0
    changed = 0

    if forwards and dst_v.order >= 160:
        crossed_1_13 = _crossed(src_v, dst_v, 160)
        mcp = mc / "mcpatcher"
        opt = mc / "optifine"
        if mcp.is_dir():
            if opt.is_dir():
                merge_dirs(mcp, opt)
            else:
                rename_case_safe(mcp, opt)
            changed += 1

        if opt.is_dir():
            # mcpatcher/mob -> optifine/random/entity
            if (opt / "mob").is_dir():
                target_ent = opt / "random" / "entity"
                target_ent.parent.mkdir(parents=True, exist_ok=True)
                if target_ent.is_dir():
                    merge_dirs(opt / "mob", target_ent)
                else:
                    rename_case_safe(opt / "mob", target_ent)
                changed += 1

            # Relocate misplaced root sky/*.properties (+ sibling pngs) into sky/world0/ when world0/ absent
            sky_dir = opt / "sky"
            if sky_dir.is_dir() and not (sky_dir / "world0").is_dir():
                root_sky_props = [f for f in sky_dir.iterdir() if f.is_file() and f.suffix.lower() == ".properties"]
                if root_sky_props:
                    w0 = sky_dir / "world0"
                    w0.mkdir(parents=True, exist_ok=True)
                    for child in list(sky_dir.iterdir()):
                        if child.is_file():
                            rename_case_safe(child, w0 / child.name)
                            changed += 1

            b13 = _load_data("renames_forwards.json")["blocks"]["1_13"]
            i13 = _load_data("renames_forwards.json")["items"]["1_13"]
            ids_reg = _load_data("legacy_ids.json").get("regular", {})

            for prop_file in opt.rglob("*.properties"):
                text = read_text_tolerant(prop_file)
                lines = []
                file_changed = False
                is_sky_prop = sky_dir.is_dir() and sky_dir in prop_file.parents
                has_source_key = False

                for line in text.splitlines():
                    if "=" not in line or line.lstrip().startswith(("#", "!")):
                        lines.append(line)
                        continue
                    k, v = line.split("=", 1)
                    ks = k.strip()
                    vs = v.strip()

                    if ks in ("source", "from", "to", "texture") or ks.startswith("texture."):
                        if ks == "source":
                            has_source_key = True
                        nv = _rewrite_optifine_path_ref(vs, b13, i13, apply_1_13_renames=crossed_1_13)
                        if nv != vs:
                            line = f"{ks}={nv}"
                            file_changed = True
                    elif is_sky_prop and ks == "blend":
                        nv = vs.lower()
                        if nv != vs:
                            line = f"{ks}={nv}"
                            file_changed = True
                    elif crossed_1_13 and ks in ("matchItems", "items", "matchBlocks"):
                        tokens = vs.split()
                        new_tokens = []
                        tok_changed = False
                        for tok in tokens:
                            if tok in ids_reg:
                                new_tokens.append("minecraft:" + ids_reg[tok])
                                tok_changed = True
                            else:
                                new_tokens.append(tok)
                        if tok_changed:
                            line = f"{ks}={' '.join(new_tokens)}"
                            file_changed = True
                    elif crossed_1_13 and ks == "metadata":
                        # Obsolete numeric metadata in 1.13+
                        file_changed = True
                        continue
                    lines.append(line)

                # In legacy OptiFine custom sky, omitting source= implicitly binds ./<stem>.png;
                # write it explicitly for stricter modern OptiFine / Interop parsers.
                if is_sky_prop and not has_source_key:
                    sibling_png = prop_file.parent / f"{prop_file.stem}.png"
                    if sibling_png.is_file():
                        lines.append(f"source=./{sibling_png.name}")
                        file_changed = True

                if file_changed:
                    prop_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
                    changed += 1

    elif not forwards and _crossed_down(src_v, dst_v, 160):
        opt = mc / "optifine"
        mcp = mc / "mcpatcher"
        if opt.is_dir():
            if (opt / "random" / "entity").is_dir() and not (opt / "mob").exists():
                rename_case_safe(opt / "random" / "entity", opt / "mob")
                changed += 1
            if mcp.is_dir():
                merge_dirs(opt, mcp)
            else:
                rename_case_safe(opt, mcp)
            changed += 1

            for prop_file in mcp.rglob("*.properties"):
                text = read_text_tolerant(prop_file)
                new_text = (
                    text.replace("textures/block/", "textures/blocks/")
                    .replace("textures/item/", "textures/items/")
                    .replace("optifine/", "mcpatcher/")
                )
                if new_text != text:
                    prop_file.write_text(new_text, encoding="utf-8", newline="\n")
                    changed += 1

    return changed


def _handle_shaders(
    pack_root: Path,
    src_v: VersionInfo,
    dst_v: VersionInfo,
    shader_policy: str,
    warnings: list[str],
) -> int:
    """Handle core & post-effect shaders safely across major GLSL/rendering engine breaks."""
    assets = pack_root / "assets"
    if not assets.is_dir() or shader_policy == "keep":
        return 0

    shader_dirs: list[Path] = []
    for ns in assets.iterdir():
        if not ns.is_dir():
            continue
        for sub in ("shaders", "post_effect"):
            p = ns / sub
            if p.is_dir():
                shader_dirs.append(p)
    if not shader_dirs:
        return 0

    crossed_break = False
    if dst_v.order < 201:
        # Core shaders didn't exist before 1.17
        crossed_break = True
    else:
        lo, hi = min(src_v.order, dst_v.order), max(src_v.order, dst_v.order)
        for brk in SHADER_BREAK_ORDERS:
            if lo < brk <= hi:
                crossed_break = True
                break

    if shader_policy == "remove" or (shader_policy == "auto" and crossed_break):
        removed_files = 0
        for sd in shader_dirs:
            removed_files += sum(1 for f in sd.rglob("*") if f.is_file())
            shutil.rmtree(sd, ignore_errors=True)
        if removed_files:
            warnings.append(
                f"已自动移除 {removed_files} 个跨版本不兼容的着色器文件（防止进入游戏时触发「资源重载失败」），所有贴图与模型均已完整保留"
            )
        return removed_files

    return 0


def _handle_atlases(pack_root: Path, src_v: VersionInfo, dst_v: VersionInfo, forwards: bool) -> int:
    """Manage 1.19.3+ texture atlases cleanly without bloating blocks.json."""
    mc = pack_root / "assets" / "minecraft"
    atlases_dir = mc / "atlases"
    textures_dir = mc / "textures"
    changed = 0

    if forwards:
        # 1.19.3+: only register CUSTOM non-vanilla texture subfolders in atlases/blocks.json
        if _crossed(src_v, dst_v, 223) and textures_dir.is_dir():
            custom_sources = []
            for child in sorted(textures_dir.iterdir()):
                if child.is_dir() and child.name.lower() not in STANDARD_TEXTURE_DIRS:
                    custom_sources.append({
                        "type": "directory",
                        "source": child.name,
                        "prefix": f"{child.name}/",
                    })
            if custom_sources:
                blocks_atlas = atlases_dir / "blocks.json"
                if blocks_atlas.is_file():
                    data, _, err = read_json_lenient(blocks_atlas)
                    if not err and isinstance(data, dict) and isinstance(data.get("sources"), list):
                        existing = {(s.get("type"), s.get("source")) for s in data["sources"] if isinstance(s, dict)}
                        for cs in custom_sources:
                            if (cs["type"], cs["source"]) not in existing:
                                data["sources"].append(cs)
                        write_json_strict(blocks_atlas, data)
                        changed += 1
                else:
                    write_json_strict(blocks_atlas, {"sources": custom_sources})
                    changed += 1

        # Remove obsolete atlas definitions in newer MC versions
        if dst_v.order >= 246 and (atlases_dir / "mob_effects.json").is_file():
            (atlases_dir / "mob_effects.json").unlink(missing_ok=True)
            changed += 1
        if dst_v.order >= 262:
            for obs in ("beds.json", "signs.json"):
                if (atlases_dir / obs).is_file():
                    (atlases_dir / obs).unlink(missing_ok=True)
                    changed += 1
        if dst_v.order >= 263 and (atlases_dir / "armor_trims.json").is_file():
            (atlases_dir / "armor_trims.json").unlink(missing_ok=True)
            changed += 1
    else:
        if _crossed_down(src_v, dst_v, 223) and atlases_dir.is_dir():
            shutil.rmtree(atlases_dir, ignore_errors=True)
            changed += 1

    return changed


def _sanitize_all_json_and_animations(pack_root: Path, target: VersionInfo) -> tuple[int, list[str]]:
    """Repair BOM, comments, trailing commas, and invalid animation frametimes across all JSON/mcmeta files."""
    repaired_count = 0
    bad_files: list[str] = []

    for p in pack_root.rglob("*"):
        if not p.is_file():
            continue
        low = p.name.lower()
        if not (low.endswith(".json") or low.endswith(".mcmeta")):
            continue
        if p == pack_root / "pack.mcmeta":
            continue  # Handled explicitly by pack.mcmeta step

        data, was_repaired, err = read_json_lenient(p)
        if err is not None:
            bad_files.append(f"{p.relative_to(pack_root).as_posix()}: {err}")
            continue

        # Fix invalid animation frametime <= 0 (crashes MC 1.13+)
        anim_fixed = False
        if low.endswith(".png.mcmeta") and isinstance(data, dict) and isinstance(data.get("animation"), dict):
            anim = data["animation"]
            if "frametime" in anim:
                try:
                    if int(anim["frametime"]) < 1:
                        anim["frametime"] = 1
                        anim_fixed = True
                except (TypeError, ValueError):
                    anim["frametime"] = 1
                    anim_fixed = True
            # Fix legacy frames containing negative/zero time
            if isinstance(anim.get("frames"), list):
                for fr in anim["frames"]:
                    if isinstance(fr, dict) and "time" in fr:
                        try:
                            if int(fr["time"]) < 1:
                                fr["time"] = 1
                                anim_fixed = True
                        except (TypeError, ValueError):
                            fr["time"] = 1
                            anim_fixed = True

        if was_repaired or anim_fixed:
            write_json_strict(p, data)
            repaired_count += 1

    # Remove deprecated title .png.mcmeta files in 1.21.6+
    if target.order >= 246:
        title_dir = pack_root / "assets" / "minecraft" / "textures" / "gui" / "title"
        for name in ("edition", "minceraft", "minecraft", "realms"):
            m = title_dir / f"{name}.png.mcmeta"
            if m.is_file():
                m.unlink(missing_ok=True)
                repaired_count += 1

    return repaired_count, bad_files


def _update_pack_mcmeta(
    pack_root: Path,
    target: VersionInfo,
    description_override: str | None = None,
) -> dict[str, Any]:
    """Rewrite pack.mcmeta strictly matching target Minecraft version (1.7 - 26.4)."""
    mcmeta_path = pack_root / "pack.mcmeta"
    existing: dict[str, Any] = {}
    if mcmeta_path.is_file():
        parsed, _, err = read_json_lenient(mcmeta_path)
        if not err and isinstance(parsed, dict):
            existing = parsed

    existing_pack = existing.get("pack") if isinstance(existing.get("pack"), dict) else {}
    existing["pack"] = build_pack_mcmeta_pack_section(target, existing_pack, description_override)

    # Fix overlays schema for 1.21.9+ vs <= 1.21.8 vs <= 1.20.1
    if "overlays" in existing:
        if target.order < 232:
            existing.pop("overlays", None)
        elif isinstance(existing["overlays"], dict) and isinstance(existing["overlays"].get("entries"), list):
            new_entries = []
            for entry in existing["overlays"]["entries"]:
                if not isinstance(entry, dict):
                    continue
                e = dict(entry)
                if target.uses_min_max_format:
                    e.pop("formats", None)
                    e.setdefault("min_format", [target.pack_format, target.minor])
                    e.setdefault("max_format", target.pack_format)
                else:
                    e.pop("min_format", None)
                    e.pop("max_format", None)
                    e.setdefault("formats", [target.pack_format, target.pack_format])
                new_entries.append(e)
            existing["overlays"]["entries"] = new_entries

    # Remove 'filter' block when targeting < 1.19
    if target.order < 222 and "filter" in existing:
        existing.pop("filter", None)

    write_json_strict(mcmeta_path, existing)
    return existing


def _convert_particles_1_18(pack_root: Path, forwards: bool) -> int:
    pdir = pack_root / "assets" / "minecraft" / "particles"
    if not pdir.is_dir():
        return 0
    if forwards:
        barrier = pdir / "barrier.json"
        light = pdir / "light.json"
        if barrier.is_file():
            rename_case_safe(barrier, pdir / "block_marker.json")
            light.unlink(missing_ok=True)
            return 1
        if light.is_file():
            rename_case_safe(light, pdir / "block_marker.json")
            return 1
    else:
        bm = pdir / "block_marker.json"
        if bm.is_file():
            copy_asset_with_mcmeta(bm, pdir / "barrier.json", overwrite=True)
            rename_case_safe(bm, pdir / "light.json")
            return 1
    return 0


# ---------------------------------------------------------------------------
# Main public conversion entry point
# ---------------------------------------------------------------------------

def convert_pack(
    source_path: Path,
    output_path: Path,
    options: ConversionOptions,
    progress_cb: ProgressCallback | None = None,
) -> ConversionResult:
    """Convert any Minecraft resource pack (.zip or folder) between 1.7.2 and 26.4."""
    t0 = time.perf_counter()
    source_path = Path(source_path)
    output_path = Path(output_path)

    steps_log: list[dict[str, Any]] = []
    notes: list[str] = []
    warnings: list[str] = []

    source_v: VersionInfo | None = None
    target_v: VersionInfo | None = None
    direction = "normalize"
    work_session = WORK_DIR / f"job_{uuid.uuid4().hex[:10]}"
    total_steps = 10
    step_idx = 0

    def emit(name: str, detail: str) -> None:
        nonlocal step_idx
        step_idx += 1
        steps_log.append({"step": step_idx, "name": name, "detail": detail})
        if progress_cb:
            progress_cb(min(step_idx, total_steps), total_steps, name, detail)

    try:
        target_v = resolve_version(options.to_version)

        # Resolve source version (auto-detect or explicit)
        if options.from_version.strip().lower() == "auto":
            inspection = inspect_pack(source_path)
            source_v = resolve_version(inspection.detected_version)
            notes.append(f"自动识别源版本：{source_v.id}（置信度：{inspection.detection_confidence}）")
        else:
            source_v = resolve_version(options.from_version)

        if target_v.order > source_v.order:
            direction = "upgrade"
        elif target_v.order < source_v.order:
            direction = "downgrade"
        else:
            direction = "normalize"

        forwards = direction != "downgrade"

        # 1. Extract & unwrap
        pack_root, extract_notes = extract_pack(source_path, work_session)
        notes.extend(extract_notes)
        emit("解包与结构规整", f"已就绪：{source_path.name}" + (f"（{extract_notes[0]}）" if extract_notes else ""))

        # 2. Filename casing & illegal char sanitization
        if target_v.order >= 142:
            fixed_names = _sanitize_filenames_lowercase(pack_root, preserve_legacy_lang=False)
        else:
            fixed_names = 0
        emit("文件名规范化", f"规范化了 {fixed_names} 个非法或大写资源路径")

        # 3 & 4. Structural renames & Texture Slicers in exact chronological / reverse-chronological order
        renamed = 0
        tex_details: list[str] = []

        if direction == "upgrade":
            renamed = _apply_name_renames_forwards(pack_root, source_v, target_v)

            if _crossed(source_v, target_v, 120):
                item_dir = "item" if target_v.order >= 160 else "items"
                block_dir = "block" if target_v.order >= 160 else "blocks"
                c_frames = convert_compass_clock_forwards(pack_root, item_dir)
                if c_frames:
                    tex_details.append(f"拆分指南针/时钟帧 {c_frames} 张")
                rs_cnt = convert_redstone_dust_1_9_forwards(pack_root, block_dir)
                if rs_cnt:
                    tex_details.append(f"重构 1.9+ 红石粉贴图 {rs_cnt} 张")
                if create_offhand_slots_1_9(pack_root):
                    tex_details.append("生成 1.9 副手快捷栏框")

            if _crossed(source_v, target_v, 160):
                w_cnt = convert_water_forwards_1_13(pack_root)
                if w_cnt:
                    tex_details.append(f"水体贴图灰度化 {w_cnt} 张")
                if convert_map_icons_1_13(pack_root, forwards=True):
                    tex_details.append("重排 1.13 地图图标")

            if _crossed(source_v, target_v, 170):
                s14 = run_slicer_spec(pack_root, _load_data("slicer_1_14.json"), skip_empty_sprites=options.skip_empty_sprites)
                if s14["sprites_created"]:
                    tex_details.append(f"1.14 切片（粒子/画/状态）{s14['sprites_created']} 张")

            if _crossed(source_v, target_v, 182):
                ch_cnt = convert_chests_1_15_forwards(pack_root)
                if ch_cnt:
                    tex_details.append(f"1.15 箱子 UV 翻转与拆分 {ch_cnt} 组")

            if _crossed(source_v, target_v, 212):
                if patch_inventory_effect_1_18(pack_root, forwards=True):
                    tex_details.append("1.18 背包紧凑状态栏补全")
                _convert_particles_1_18(pack_root, forwards=True)

            if _crossed(source_v, target_v, 223):
                if convert_creative_tabs_1_19_3(pack_root):
                    tex_details.append("1.19.3 创造模式标签重排")

            if _crossed(source_v, target_v, 224):
                if create_widget_sliders_1_19_4(pack_root):
                    tex_details.append("1.19.4 滑块贴图提取")

            if _crossed(source_v, target_v, 231):
                if convert_title_logo_1_20(pack_root):
                    tex_details.append("1.20 标题 Logo 横排拼接")

            if _crossed(source_v, target_v, 232):
                s20_spec = _load_data("slicer_1_20_2.json")
                # Snapshot sheet sizes BEFORE slicer deletes source sheets (needed for P1 OptiFine anim conversion)
                sheet_sizes_20: dict[str, tuple[int, int]] = {}
                for _ent in s20_spec["slices"]:
                    _in_rel = _ent["input"]
                    _in_p = pack_root / _in_rel
                    if _in_p.is_file():
                        try:
                            from PIL import Image as _PILImage

                            with _PILImage.open(_in_p) as _im:
                                sheet_sizes_20[_in_rel.lower()] = _im.size
                        except Exception:
                            pass
                s20 = run_slicer_spec(pack_root, s20_spec["slices"], skip_empty_sprites=options.skip_empty_sprites)
                anim20 = convert_optifine_anim_to_sprites_1_20_2(
                    pack_root,
                    s20_spec["slices"],
                    sheet_sizes_20,
                    skip_empty_sprites=options.skip_empty_sprites,
                )
                for src_rel, dst_rel in s20_spec.get("moves", []):
                    move_asset_with_mcmeta(pack_root / src_rel, pack_root / dst_rel)
                clips_n = run_clips_1_20_2(pack_root, s20_spec.get("clips", []))
                if s20["sprites_created"] or clips_n or anim20["sprites_animated"]:
                    msg = f"1.20.2 官方 GUI 切片 {s20['sprites_created']} 张、容器裁切 {clips_n} 张"
                    if anim20["sprites_animated"]:
                        msg += f"、动态 HUD 转原版精灵动画 {anim20['sprites_animated']} 项"
                    tex_details.append(msg)

            if _crossed(source_v, target_v, 236):
                s205 = run_slicer_spec(pack_root, _load_data("slicer_1_20_5.json"), skip_empty_sprites=options.skip_empty_sprites)
                if s205["sprites_created"]:
                    tex_details.append(f"1.20.5 地图装饰切片 {s205['sprites_created']} 张")

            if _crossed(source_v, target_v, 251):
                m_cnt = run_moon_phases_1_21_11(pack_root, _load_data("slicer_1_21_11.json"), forwards=True)
                if m_cnt:
                    tex_details.append(f"1.21.11 月相天体切片 {m_cnt} 张")

            if _crossed(source_v, target_v, 262):
                s262 = run_slicer_spec(pack_root, _load_data("slicer_26_2.json"), skip_empty_sprites=False)
                if s262["sprites_created"]:
                    tex_details.append(f"26.2 床与告示牌方块化重映射 {s262['sprites_created']} 张")

            # Run 1.20.6 -> 26.4 modern asset moves AFTER slicers so slicer outputs
            # (e.g. fishing_hook, effect_background_small, social_interactions) are also moved cleanly!
            renamed += _apply_modern_asset_moves_forwards(pack_root, source_v, target_v)
            emit("资源路径与命名迁移", f"完成了 {renamed} 项方块/物品/实体/装备/纹饰路径迁移")
            emit("贴图切片与图集重构", "；".join(tex_details) if tex_details else "无需重构图集切片")

        elif direction == "downgrade":
            # Reverse 26.4 -> 1.20.6 modern asset moves FIRST so sprites return to their pre-move paths
            # before reverse slicers stitch them back!
            renamed = _apply_modern_asset_moves_backwards(pack_root, source_v, target_v)

            if _crossed_down(source_v, target_v, 262):
                rb = reverse_slicer_26_2(pack_root, _load_data("slicer_26_2.json"))
                if rb:
                    tex_details.append(f"回拼 26.2 床/告示牌实体贴图 {rb} 张")

            if _crossed_down(source_v, target_v, 251):
                m_cnt = run_moon_phases_1_21_11(pack_root, _load_data("slicer_1_21_11.json"), forwards=False)
                if m_cnt:
                    tex_details.append(f"回拼 moon_phases.png（{m_cnt} 月相）")

            if _crossed_down(source_v, target_v, 236):
                r205 = run_reverse_stitch(pack_root, _load_data("slicer_1_20_5.json"), delete_sprites=True)
                if r205["sheets_rebuilt"]:
                    tex_details.append("回拼 map_icons.png")

            if _crossed_down(source_v, target_v, 232):
                s20_spec = _load_data("slicer_1_20_2.json")
                for src_rel, dst_rel in s20_spec.get("moves", []):
                    move_asset_with_mcmeta(pack_root / dst_rel, pack_root / src_rel)
                r20 = run_reverse_stitch(pack_root, s20_spec["slices"], delete_sprites=True)
                if r20["sheets_rebuilt"]:
                    tex_details.append(f"回拼 1.20.1 及以下 GUI 图集 {r20['sheets_rebuilt']} 张")

            if _crossed_down(source_v, target_v, 212):
                patch_inventory_effect_1_18(pack_root, forwards=False)
                _convert_particles_1_18(pack_root, forwards=False)

            if _crossed_down(source_v, target_v, 182):
                ch_cnt = convert_chests_1_15_backwards(pack_root)
                if ch_cnt:
                    tex_details.append(f"还原 1.14 箱子 UV 与大箱子 {ch_cnt} 组")

            if _crossed_down(source_v, target_v, 170):
                r14 = run_reverse_stitch(pack_root, _load_data("slicer_1_14.json"), delete_sprites=True)
                if r14["sheets_rebuilt"]:
                    tex_details.append(f"回拼 1.13 粒子/画/状态图集 {r14['sheets_rebuilt']} 张")

            # Now run reverse path/name migrations (26.4 -> 1.13 flattening reverse)
            renamed += _apply_name_renames_backwards(pack_root, source_v, target_v)
            emit("资源路径与命名迁移", f"完成了 {renamed} 项方块/物品/实体/装备/纹饰反向迁移")

            # Post-rename legacy image ops (glint now at enchanted_item_glint, water at blocks/, compass at items/)
            if _crossed_down(source_v, target_v, 182):
                convert_enchant_glint_1_15(pack_root, forwards=False)

            if _crossed_down(source_v, target_v, 160):
                w_cnt = convert_water_backwards_1_12(pack_root)
                if w_cnt:
                    tex_details.append(f"还原 1.12 蓝色水体贴图 {w_cnt} 张")
                convert_map_icons_1_13(pack_root, forwards=False)

            if _crossed_down(source_v, target_v, 120):
                item_dir = "items" if target_v.order < 160 else "item"
                block_dir = "blocks" if target_v.order < 160 else "block"
                cc = convert_compass_clock_backwards(pack_root, item_dir)
                if cc:
                    tex_details.append(f"合并 1.8 指南针/时钟长条贴图 {cc} 张")
                rs_cnt = convert_redstone_dust_1_9_backwards(pack_root, block_dir)
                if rs_cnt:
                    tex_details.append(f"还原 1.8 红石粉贴图 {rs_cnt} 张")

            emit("贴图切片与图集重构", "；".join(tex_details) if tex_details else "无需重构图集切片")

        else:
            emit("资源路径与命名迁移", "同版本规整模式，保留原有路径结构")
            emit("贴图切片与图集重构", "同版本规整模式，无需重构切片")

        # 5. Models, Blockstates, and 1.21.4+ Item Definitions
        m_cnt = _convert_models(pack_root, source_v, target_v, forwards, gui_light=options.gui_light)
        bs_cnt = _convert_blockstates(pack_root, source_v, target_v, forwards)
        item_def_note = ""
        if direction == "upgrade" and _crossed(source_v, target_v, 244):
            id_stats = migrate_overrides_to_items_1_21_4(pack_root)
            if id_stats["items_created"] or id_stats["overrides_cleaned"]:
                item_def_note = f"，生成 1.21.4+ 物品定义 {id_stats['items_created']} 个"
        elif direction == "downgrade" and _crossed_down(source_v, target_v, 244):
            # Already downgraded in Step 3 before pre-1.21.4 model renames; sweep any remaining items/
            id_stats = downgrade_items_to_overrides_pre_1_21_4(pack_root)
            if id_stats["models_updated"] or id_stats["items_removed"]:
                item_def_note = "，已还原传统 overrides"

        # If targeting 1.7, strip models/ & blockstates/ which 1.7 doesn't support
        if target_v.order <= 105:
            mc_dir = pack_root / "assets" / "minecraft"
            for sub in ("models", "blockstates"):
                if (mc_dir / sub).is_dir():
                    shutil.rmtree(mc_dir / sub, ignore_errors=True)
            item_def_note += "（1.7 模式：移除 1.8+ 模型 JSON）"

        emit("模型与物品定义转换", f"更新模型 {m_cnt} 个、方块状态 {bs_cnt} 个{item_def_note}")

        # 6. Language & OptiFine/MCPatcher
        lang_cnt = _convert_lang_files(pack_root, source_v, target_v, forwards)
        of_cnt = _convert_optifine_mcpatcher(pack_root, source_v, target_v, forwards)
        emit("语言文件与 OptiFine 适配", f"转换语言文件 {lang_cnt} 个，OptiFine/MCPatcher 适配 {of_cnt} 项")

        # 7. Atlases & Shaders compatibility
        atlas_cnt = _handle_atlases(pack_root, source_v, target_v, forwards)
        shader_cnt = _handle_shaders(pack_root, source_v, target_v, options.shader_policy, warnings)
        emit("图集与着色器兼容性处理", f"调整图集 {atlas_cnt} 项，处理不兼容着色器 {shader_cnt} 项")

        # 8. Strict JSON & Animation Sanitization + pack.mcmeta
        repaired_json = 0
        if options.sanitize_json:
            repaired_json, bad_jsons = _sanitize_all_json_and_animations(pack_root, target_v)
            for bj in bad_jsons[:10]:
                warnings.append(f"无法自动修复的损坏 JSON：{bj}")
        _update_pack_mcmeta(pack_root, target_v, options.description_override)
        cleanup_empty_dirs(pack_root)
        emit("JSON 严格校验与 pack.mcmeta 生成", f"写入 {target_v.id} 标准元数据（format {target_v.format_label}），修复 {repaired_json} 个非标准 JSON/动画配置")

        # 9. In-game readiness validation
        val_report: ValidationReport = validate_pack(pack_root, target_v)
        emit(
            "游戏可加载性自检",
            f"校验 {val_report.json_checked} 个 JSON、{val_report.png_checked} 张贴图 — 状态：{val_report.status}",
        )

        # 10. Package output
        final_out = package_pack(pack_root, output_path, as_folder=options.output_as_folder)
        emit("打包输出完成", f"已保存至 {final_out.name}")

        elapsed = int((time.perf_counter() - t0) * 1000)
        return ConversionResult(
            success=True,
            source_path=str(source_path.resolve()),
            output_path=str(final_out.resolve()),
            from_version=source_v.id,
            to_version=target_v.id,
            direction=direction,
            elapsed_ms=elapsed,
            steps_log=steps_log,
            notes=notes,
            warnings=warnings,
            validation=val_report.to_dict(),
        )

    except Exception as exc:
        elapsed = int((time.perf_counter() - t0) * 1000)
        return ConversionResult(
            success=False,
            source_path=str(source_path),
            output_path=str(output_path),
            from_version=source_v.id if source_v else options.from_version,
            to_version=target_v.id if target_v else options.to_version,
            direction=direction,
            elapsed_ms=elapsed,
            steps_log=steps_log,
            notes=notes,
            warnings=warnings,
            error=str(exc),
        )
    finally:
        # Always clean temporary work dir inside .cache/work
        if work_session.exists():
            rmtree_force(work_session)
