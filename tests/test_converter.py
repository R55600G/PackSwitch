"""Comprehensive end-to-end tests for PackSwitch (Minecraft 1.7.2 <-> 26.4)."""

from __future__ import annotations

import io
import json
import tempfile
import time
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.env_isolation import CACHE_ROOT, PROJECT_ROOT, TMP_DIR
from app.converter.detector import inspect_pack
from app.converter.pipeline import ConversionOptions, convert_pack
from app.converter.versions import get_all_versions, resolve_version
from app.server import app


def _png_bytes(w: int, h: int, color: tuple[int, int, int, int] = (200, 80, 60, 255)) -> bytes:
    img = Image.new("RGBA", (w, h), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _create_mega_legacy_1_8_zip(zip_path: Path) -> Path:
    """Create a rich, realistic, edge-case-packed 1.8.9 resource pack zip (nested root, BOM/comments, HD icons, shaders, CIT)."""
    prefix = "WrapperFolder/MyLegacyPvP/"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        # Malformed pack.mcmeta with BOM + comment + trailing comma!
        mcmeta_bad = "\ufeff{\n  // legacy pvp pack\n  \"pack\": {\n    \"pack_format\": 1,\n    \"description\": \"§bLegacy §l1.8.9 Pack\",\n  },\n}\n"
        zf.writestr(prefix + "pack.mcmeta", mcmeta_bad.encode("utf-8"))
        zf.writestr(prefix + "pack.png", _png_bytes(64, 64, (40, 140, 255, 255)))
        zf.writestr("__MACOSX/._pack.mcmeta", b"junk")

        # 1.8 blocks (including cyclic grass + water + brick + door + stone_slab_top)
        zf.writestr(prefix + "assets/minecraft/textures/blocks/grass_top.png", _png_bytes(16, 16, (90, 180, 60, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/blocks/tallgrass.png", _png_bytes(16, 16, (80, 170, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/blocks/brick.png", _png_bytes(16, 16, (180, 70, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/blocks/stone_slab_top.png", _png_bytes(16, 16, (160, 160, 160, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/blocks/door_wood_lower.png", _png_bytes(16, 16, (140, 95, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/blocks/water_still.png", _png_bytes(16, 512, (30, 80, 240, 200)))
        # Invalid frametime=0 animation mcmeta
        zf.writestr(
            prefix + "assets/minecraft/textures/blocks/water_still.png.mcmeta",
            '{"animation": {"frametime": 0, /* broken */}}',
        )

        # 1.8 items (including dye split, golden apple, compass 32-frame strip)
        zf.writestr(prefix + "assets/minecraft/textures/items/apple_golden.png", _png_bytes(16, 16, (255, 215, 0, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/items/bow_standby.png", _png_bytes(16, 16, (130, 80, 40, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/items/dye_powder_black.png", _png_bytes(16, 16, (20, 20, 20, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/items/compass.png", _png_bytes(16, 512, (200, 200, 200, 255)))

        # HD 512x512 icons.png with opaque hearts + crosshair, but EMPTY frozen heart slot (178..196)
        icons = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
        # Draw crosshair at (0..30, 0..30) and full heart at (104..122, 0..18)
        icons.paste(Image.new("RGBA", (30, 30), (255, 255, 255, 255)), (0, 0))
        icons.paste(Image.new("RGBA", (18, 18), (220, 30, 30, 255)), (104, 0))
        buf = io.BytesIO()
        icons.save(buf, format="PNG")
        zf.writestr(prefix + "assets/minecraft/textures/gui/icons.png", buf.getvalue())

        # 1.8 widgets.png (opaque hotbar & buttons, empty offhand area)
        widgets = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        widgets.paste(Image.new("RGBA", (182, 22), (60, 60, 70, 230)), (0, 0))
        widgets.paste(Image.new("RGBA", (200, 60), (110, 110, 120, 255)), (0, 46))
        buf = io.BytesIO()
        widgets.save(buf, format="PNG")
        zf.writestr(prefix + "assets/minecraft/textures/gui/widgets.png", buf.getvalue())

        zf.writestr(prefix + "assets/minecraft/textures/gui/container/inventory.png", _png_bytes(256, 256, (198, 198, 198, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/gui/title/minecraft.png", _png_bytes(256, 256, (210, 210, 210, 255)))

        # Particles, Paintings, Map Icons
        zf.writestr(prefix + "assets/minecraft/textures/particle/particles.png", _png_bytes(256, 256, (255, 255, 255, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/painting/paintings_kristoffer_zetterstrand.png", _png_bytes(256, 256, (180, 140, 100, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/map/map_icons.png", _png_bytes(32, 32, (255, 255, 255, 255)))

        # Chests, Beds, Signs, Entities, Armor, Glint, Celestials, Trims
        zf.writestr(prefix + "assets/minecraft/textures/entity/chest/normal.png", _png_bytes(64, 64, (165, 115, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/chest/normal_double.png", _png_bytes(128, 64, (165, 115, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/bed/red.png", _png_bytes(64, 64, (200, 40, 40, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/signs/oak.png", _png_bytes(64, 32, (160, 120, 70, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/signs/hanging/oak.png", _png_bytes(64, 32, (150, 110, 60, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/cat/black.png", _png_bytes(64, 32, (25, 25, 25, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/cow/cow.png", _png_bytes(64, 32, (100, 70, 50, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/rabbit/white.png", _png_bytes(64, 32, (245, 245, 245, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/elytra.png", _png_bytes(64, 32, (130, 130, 140, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/entity/trident.png", _png_bytes(32, 32, (80, 190, 180, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/models/armor/diamond_layer_1.png", _png_bytes(64, 32, (70, 220, 220, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/models/armor/diamond_layer_2.png", _png_bytes(64, 32, (70, 210, 210, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/models/armor/leather_layer_1_overlay.png", _png_bytes(64, 32, (255, 255, 255, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/misc/enchanted_item_glint.png", _png_bytes(64, 64, (190, 190, 190, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/environment/sun.png", _png_bytes(32, 32, (255, 240, 160, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/environment/moon_phases.png", _png_bytes(128, 64, (235, 235, 255, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/trims/color_palettes/diamond.png", _png_bytes(8, 1, (80, 230, 230, 255)))
        zf.writestr(prefix + "assets/minecraft/textures/trims/color_palettes/trim_palette.png", _png_bytes(8, 1, (180, 180, 180, 255)))

        # Models + Overrides + 1.8 Display + Blockstate
        bow_model = {
            "parent": "item/generated",
            "textures": {"layer0": "items/bow_standby"},
            "display": {
                "firstperson": {"rotation": [0, -90, 25], "translation": [0, 4, 2], "scale": [1.7, 1.7, 1.7]},
            },
            "overrides": [
                {"predicate": {"pulling": 1}, "model": "item/bow_pulling_0"},
                {"predicate": {"pulling": 1, "pull": 0.65}, "model": "item/bow_pulling_1"},
                {"predicate": {"pulling": 1, "pull": 0.9}, "model": "item/bow_pulling_2"},
            ],
        }
        zf.writestr(prefix + "assets/minecraft/models/item/bow.json", json.dumps(bow_model))

        paper_model = {
            "parent": "item/generated",
            "textures": {"layer0": "items/paper"},
            "overrides": [
                {"predicate": {"custom_model_data": 1001}, "model": "item/custom_katana"},
                {"predicate": {"custom_model_data": 1002}, "model": "item/custom_wand"},
            ],
        }
        zf.writestr(prefix + "assets/minecraft/models/item/paper.json", json.dumps(paper_model))
        zf.writestr(prefix + "assets/minecraft/blockstates/brick.json", json.dumps({"variants": {"normal": {"model": "brick"}}}))

        # Lang files (1.8 uppercase country code)
        zf.writestr(prefix + "assets/minecraft/lang/en_US.lang", "tile.stone.name=Custom Stone\nitem.appleGold.name=Gapple\n")
        zf.writestr(prefix + "assets/minecraft/lang/zh_CN.lang", "tile.stone.name=自定义石头\n")

        # MCPatcher CIT + legacy core shader
        zf.writestr(
            prefix + "assets/minecraft/mcpatcher/cit/sword.properties",
            "type=item\nmatchItems=276\ntexture=textures/items/gold_sword.png\n",
        )
        zf.writestr(prefix + "assets/minecraft/shaders/core/rendertype_gui.vsh", "#version 150\nvoid main(){}\n")

    return zip_path


def test_isolation_stays_inside_project():
    assert str(Path(tempfile.gettempdir()).resolve()).startswith(str(PROJECT_ROOT.resolve()))
    assert TMP_DIR.is_dir()
    assert CACHE_ROOT.is_dir()


def test_version_registry_complete_1_7_to_26_4():
    versions = get_all_versions()
    ids = {v.id for v in versions}
    for must_have in ("1.7.2", "1.7.10", "1.8.9", "1.12.2", "1.14.4", "1.16.5", "1.19.4", "1.20.1", "1.20.2", "1.21.1", "1.21.4", "1.21.5", "1.21.10", "1.21.11", "26.1.2", "26.2", "26.3", "26.4-pre-2"):
        assert must_have in ids
    assert resolve_version("latest").id == "26.3"
    assert resolve_version("1.7").id == "1.7.10"
    assert resolve_version("26.1").id == "26.1.2"
    assert resolve_version("26.3").uses_min_max_format is True
    assert resolve_version("26.3").pack_format == 97
    assert resolve_version("26.3").minor == 1


def test_full_upgrade_1_8_9_to_26_3_and_downgrade_back(tmp_path: Path):
    src_zip = _create_mega_legacy_1_8_zip(tmp_path / "legacy_1_8_9.zip")

    # 1. Smart Auto-Detection
    info = inspect_pack(src_zip)
    assert info.detected_version == "1.8.9"
    assert info.is_nested_root is True
    assert info.has_mcpatcher is True
    assert info.has_shaders is True
    assert info.icon_data_url is not None and info.icon_data_url.startswith("data:image/png;base64,")

    # 2. Full Upgrade: 1.8.9 -> 26.3
    out_26_3 = tmp_path / "converted_26_3.zip"
    res = convert_pack(src_zip, out_26_3, ConversionOptions(from_version="auto", to_version="26.3"))
    assert res.success, res.error
    assert res.direction == "upgrade"
    assert res.validation is not None
    assert res.validation["status"] == "ready", res.validation

    with zipfile.ZipFile(out_26_3, "r") as zf:
        names = set(zf.namelist())
        # Root unwrapped cleanly
        assert "pack.mcmeta" in names
        assert not any(n.startswith("WrapperFolder/") for n in names)

        # 26.3 pack.mcmeta schema
        mcmeta = json.loads(zf.read("pack.mcmeta").decode("utf-8"))
        assert mcmeta["pack"]["min_format"] == [97, 1]
        assert mcmeta["pack"]["max_format"] == 97
        assert "pack_format" not in mcmeta["pack"]

        # 1.13 + 1.14 renames & dye split
        assert "assets/minecraft/textures/block/bricks.png" in names
        assert "assets/minecraft/textures/block/smooth_stone.png" in names
        assert "assets/minecraft/textures/block/oak_door_bottom.png" in names
        assert "assets/minecraft/textures/item/golden_apple.png" in names
        assert "assets/minecraft/textures/item/ink_sac.png" in names
        assert "assets/minecraft/textures/item/black_dye.png" in names
        assert "assets/minecraft/textures/item/compass_00.png" in names
        assert "assets/minecraft/textures/item/compass_31.png" in names

        # 1.13 animation frametime=0 repaired to >=1
        wmeta = json.loads(zf.read("assets/minecraft/textures/block/water_still.png.mcmeta").decode("utf-8"))
        assert wmeta["animation"]["frametime"] == 1

        # 1.14 particles & paintings
        assert "assets/minecraft/textures/particle/generic_0.png" in names
        assert "assets/minecraft/textures/painting/kebab.png" in names

        # 1.15 chests split & flipped
        assert "assets/minecraft/textures/entity/chest/normal_left.png" in names
        assert "assets/minecraft/textures/entity/chest/normal_right.png" in names
        assert "assets/minecraft/textures/entity/chest/normal_double.png" not in names

        # 1.20.2 official GUI slicer + nine-slice + skip empty frozen heart!
        assert "assets/minecraft/textures/gui/sprites/hud/crosshair.png" in names
        assert "assets/minecraft/textures/gui/sprites/hud/heart/full.png" in names
        assert "assets/minecraft/textures/gui/sprites/hud/heart/frozen_full.png" not in names  # smart empty skip!
        assert "assets/minecraft/textures/gui/sprites/hud/hotbar.png" in names
        assert "assets/minecraft/textures/gui/sprites/hud/hotbar_offhand_left.png" in names
        assert "assets/minecraft/textures/gui/sprites/widget/button.png" in names
        assert "assets/minecraft/textures/gui/sprites/widget/button.png.mcmeta" in names

        # 1.20.5 map decorations
        assert "assets/minecraft/textures/map/decorations/player.png" in names

        # 1.21.2 equipment & 1.21.5 glint
        assert "assets/minecraft/textures/entity/equipment/humanoid/diamond.png" in names
        assert "assets/minecraft/textures/entity/equipment/humanoid_leggings/diamond.png" in names
        assert "assets/minecraft/textures/entity/equipment/humanoid/leather_overlay.png" in names
        assert "assets/minecraft/textures/entity/equipment/wings/elytra.png" in names
        assert "assets/minecraft/textures/misc/enchanted_glint_item.png" in names
        assert "assets/minecraft/textures/misc/enchanted_glint_armor.png" in names

        # 1.21.4 item definitions (bow + paper custom_model_data) & overrides removed
        assert "assets/minecraft/items/bow.json" in names
        assert "assets/minecraft/items/paper.json" in names
        bow_def = json.loads(zf.read("assets/minecraft/items/bow.json").decode("utf-8"))
        assert bow_def["model"]["type"] == "minecraft:condition"
        assert bow_def["model"]["property"] == "minecraft:using_item"
        paper_def = json.loads(zf.read("assets/minecraft/items/paper.json").decode("utf-8"))
        assert paper_def["model"]["property"] == "minecraft:custom_model_data"
        assert len(paper_def["model"]["entries"]) == 2
        bow_m = json.loads(zf.read("assets/minecraft/models/item/bow.json").decode("utf-8"))
        assert "overrides" not in bow_m
        assert "firstperson_righthand" in bow_m["display"]

        # 1.21.11 celestials
        assert "assets/minecraft/textures/environment/celestial/sun.png" in names
        assert "assets/minecraft/textures/environment/celestial/moon/full_moon.png" in names

        # 26.1 entity moves
        assert "assets/minecraft/textures/entity/cat/cat_black.png" in names
        assert "assets/minecraft/textures/entity/cow/cow_temperate.png" in names
        assert "assets/minecraft/textures/entity/rabbit/rabbit_white.png" in names
        assert "assets/minecraft/textures/entity/trident/trident.png" in names

        # 26.2 bed & sign multipart block slicing
        assert "assets/minecraft/textures/block/red_bed_head_up.png" in names
        assert "assets/minecraft/textures/block/red_bed_foot_south.png" in names
        assert "assets/minecraft/textures/block/bed_down.png" in names
        assert "assets/minecraft/textures/block/oak_sign.png" in names
        assert "assets/minecraft/textures/block/oak_hanging_sign.png" in names
        assert "assets/minecraft/textures/gui/signs/oak.png" in names

        # 26.3 trim palettes
        assert "assets/minecraft/textures/palettes/trim/diamond.png" in names
        assert "assets/minecraft/textures/palettes/trim_base.png" in names

        # Lang & OptiFine & Shader safety
        assert "assets/minecraft/lang/en_us.json" in names
        assert "assets/minecraft/lang/zh_cn.json" in names
        assert "assets/minecraft/optifine/cit/sword.properties" in names
        cit_txt = zf.read("assets/minecraft/optifine/cit/sword.properties").decode("utf-8")
        assert "minecraft:diamond_sword" in cit_txt
        assert "textures/item/golden_sword.png" in cit_txt
        assert not any("/shaders/" in n for n in names)

    # 3. Full Downgrade back to 1.8.9!
    out_back_1_8 = tmp_path / "downgraded_1_8_9.zip"
    res_down = convert_pack(out_26_3, out_back_1_8, ConversionOptions(from_version="auto", to_version="1.8.9"))
    assert res_down.success, res_down.error
    assert res_down.from_version == "26.3"
    assert res_down.direction == "downgrade"
    assert res_down.validation["status"] == "ready", res_down.validation

    with zipfile.ZipFile(out_back_1_8, "r") as zf:
        names = set(zf.namelist())
        mcmeta = json.loads(zf.read("pack.mcmeta").decode("utf-8"))
        assert mcmeta["pack"]["pack_format"] == 1
        assert "min_format" not in mcmeta["pack"]
        assert "assets/minecraft/textures/blocks/brick.png" in names
        assert "assets/minecraft/textures/items/apple_golden.png" in names
        assert "assets/minecraft/textures/items/compass.png" in names
        assert "assets/minecraft/textures/entity/chest/normal_double.png" in names
        assert "assets/minecraft/textures/models/armor/diamond_layer_1.png" in names
        assert "assets/minecraft/textures/gui/icons.png" in names
        assert "assets/minecraft/textures/gui/widgets.png" in names
        assert "assets/minecraft/textures/entity/bed/red.png" in names
        assert "assets/minecraft/textures/entity/signs/oak.png" in names
        assert "assets/minecraft/textures/environment/moon_phases.png" in names
        assert "assets/minecraft/lang/en_US.lang" in names
        assert "assets/minecraft/mcpatcher/cit/sword.properties" in names
        # Restored overrides on paper.json
        pm = json.loads(zf.read("assets/minecraft/models/item/paper.json").decode("utf-8"))
        assert len(pm.get("overrides", [])) == 2

    # 4. Downgrade to 1.7.10 (strips assets/minecraft/models/ and blockstates/, keeps textures/models/armor/)
    out_1_7 = tmp_path / "downgraded_1_7_10.zip"
    res_1_7 = convert_pack(out_26_3, out_1_7, ConversionOptions(from_version="26.3", to_version="1.7.10"))
    assert res_1_7.success, res_1_7.error
    with zipfile.ZipFile(out_1_7, "r") as zf:
        names = set(zf.namelist())
        assert not any(n.startswith("assets/minecraft/models/") for n in names)
        assert not any(n.startswith("assets/minecraft/blockstates/") for n in names)
        assert "assets/minecraft/textures/models/armor/diamond_layer_1.png" in names
        assert "assets/minecraft/textures/blocks/brick.png" in names


def test_edge_cases_gbk_missing_mcmeta_odd_png_modes(tmp_path: Path):
    """Packs with GBK zip filenames, missing pack.mcmeta, palette/grayscale/non-POT PNGs should convert cleanly."""
    zip_path = tmp_path / "weird_pack.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        # Simulate Windows GBK zip filename (no UTF-8 flag!)
        info = zipfile.ZipInfo()
        info.filename = "超清材质包/assets/minecraft/textures/blocks/Stone (HD).png".encode("gb18030").decode("cp437")
        info.flag_bits = 0
        # Indexed Palette PNG with odd non-power-of-two size 48x48
        im_p = Image.new("P", (48, 48), color=5)
        buf = io.BytesIO()
        im_p.save(buf, format="PNG")
        zf.writestr(info, buf.getvalue())

        # Non-power-of-two 300x300 grayscale icons.png
        im_l = Image.new("L", (300, 300), color=180)
        buf2 = io.BytesIO()
        im_l.save(buf2, format="PNG")
        info2 = zipfile.ZipInfo()
        info2.filename = "超清材质包/assets/minecraft/textures/gui/icons.png".encode("gb18030").decode("cp437")
        info2.flag_bits = 0
        zf.writestr(info2, buf2.getvalue())

    insp = inspect_pack(zip_path)
    assert insp.has_pack_mcmeta is False
    assert insp.is_nested_root is True

    out_dir = tmp_path / "out_folder"
    res = convert_pack(
        zip_path,
        out_dir,
        ConversionOptions(from_version="1.12.2", to_version="26.3", output_as_folder=True),
    )
    assert res.success, res.error
    assert res.validation["status"] == "ready", res.validation
    assert (out_dir / "pack.mcmeta").is_file()
    assert (out_dir / "assets/minecraft/textures/block/stone_hd.png").is_file()
    assert (out_dir / "assets/minecraft/textures/gui/sprites/hud/crosshair.png").is_file()


def test_1_21_4_all_item_definitions_and_26_4_moves(tmp_path: Path):
    """Verify crossbow, fishing_rod, shield, elytra, damage overrides -> 1.21.4+ items/*.json, plus 1.21.9 & 26.4."""
    pack_dir = tmp_path / "pack_1_20_1"
    models_item = pack_dir / "assets/minecraft/models/item"
    models_item.mkdir(parents=True)
    (pack_dir / "pack.mcmeta").write_text(json.dumps({"pack": {"pack_format": 15, "description": "1.20.1"}}), encoding="utf-8")

    # Crossbow, fishing_rod, shield, elytra, iron_sword (damage)
    (models_item / "crossbow.json").write_text(json.dumps({
        "parent": "item/generated",
        "textures": {"layer0": "item/crossbow_standby"},
        "overrides": [
            {"predicate": {"pulling": 1}, "model": "item/crossbow_pulling_0"},
            {"predicate": {"pulling": 1, "pull": 0.58}, "model": "item/crossbow_pulling_1"},
            {"predicate": {"charged": 1}, "model": "item/crossbow_arrow"},
            {"predicate": {"charged": 1, "firework": 1}, "model": "item/crossbow_firework"},
        ],
    }), encoding="utf-8")
    (models_item / "fishing_rod.json").write_text(json.dumps({
        "parent": "item/handheld_rod",
        "overrides": [{"predicate": {"cast": 1}, "model": "item/fishing_rod_cast"}],
    }), encoding="utf-8")
    (models_item / "elytra.json").write_text(json.dumps({
        "parent": "item/generated",
        "overrides": [{"predicate": {"broken": 1}, "model": "item/broken_elytra"}],
    }), encoding="utf-8")
    (models_item / "iron_sword.json").write_text(json.dumps({
        "parent": "item/handheld",
        "overrides": [{"predicate": {"damage": 0.5}, "model": "item/iron_sword_worn"}],
    }), encoding="utf-8")

    # 1.21.6 chain texture + 26.3 friends/button sprite
    chain_p = pack_dir / "assets/minecraft/textures/block/chain.png"
    chain_p.parent.mkdir(parents=True, exist_ok=True)
    chain_p.write_bytes(_png_bytes(16, 16))
    btn_p = pack_dir / "assets/minecraft/textures/gui/sprites/friends/button.png"
    btn_p.parent.mkdir(parents=True, exist_ok=True)
    btn_p.write_bytes(_png_bytes(20, 20))

    out_26_4 = tmp_path / "out_26_4.zip"
    res = convert_pack(pack_dir, out_26_4, ConversionOptions(from_version="1.20.1", to_version="26.4"))
    assert res.success, res.error
    assert res.validation["status"] == "ready", res.validation

    with zipfile.ZipFile(out_26_4, "r") as zf:
        names = set(zf.namelist())
        mcmeta = json.loads(zf.read("pack.mcmeta").decode("utf-8"))
        assert mcmeta["pack"]["min_format"] == [104, 0]
        assert mcmeta["pack"]["max_format"] == 104

        cb = json.loads(zf.read("assets/minecraft/items/crossbow.json").decode("utf-8"))
        assert cb["model"]["property"] == "minecraft:charge_type"
        fr = json.loads(zf.read("assets/minecraft/items/fishing_rod.json").decode("utf-8"))
        assert fr["model"]["property"] == "minecraft:fishing_rod/cast"
        el = json.loads(zf.read("assets/minecraft/items/elytra.json").decode("utf-8"))
        assert el["model"]["property"] == "minecraft:broken"
        sw = json.loads(zf.read("assets/minecraft/items/iron_sword.json").decode("utf-8"))
        assert sw["model"]["property"] == "minecraft:damage"

        assert "assets/minecraft/textures/block/iron_chain.png" in names
        assert "assets/minecraft/textures/gui/sprites/friends/tab.png" in names


def test_fastapi_endpoints_end_to_end(tmp_path: Path):
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["ok"] is True

    r_vers = client.get("/api/versions")
    assert r_vers.status_code == 200
    assert r_vers.json()["latest_release"] == "26.3"

    src_zip = _create_mega_legacy_1_8_zip(tmp_path / "api_test_pack.zip")
    r_insp = client.post("/api/inspect", json={"path": str(src_zip)})
    assert r_insp.status_code == 200
    assert r_insp.json()["detected_version"] == "1.8.9"

    r_conv = client.post(
        "/api/convert",
        json={
            "source_path": str(src_zip),
            "from_version": "auto",
            "to_version": "1.21.4",
            "output_dir": str(tmp_path),
        },
    )
    assert r_conv.status_code == 200
    job_id = r_conv.json()["job_id"]

    # Wait for background conversion job
    for _ in range(100):
        st = client.get(f"/api/jobs/{job_id}").json()
        if st["status"] in ("completed", "failed"):
            break
        time.sleep(0.05)

    assert st["status"] == "completed", st
    assert st["result"]["success"] is True
    assert Path(st["result"]["output_path"]).is_file()


def test_audit_regressions_ntfs_case_glint_slicer_moves_and_roundtrip(tmp_path: Path):
    """Regression suite covering deep-audit fixes:
    1. Windows NTFS case-only filename lowercasing (cobblestone_mossyOLD.png -> lowercase)
    2. 1.8 -> 26.4 enchant glint colorized BEFORE 1.19.4 split
    3. Slicer -> modern asset move ordering (fishing_hook -> fishing/fishing_hook,
       effect_background_small -> effect_background, social_interactions -> pause_menu/feedback)
    4. Clean downgrade removes leftover celestial/ & slider.png & preserves shield blocking predicate
    5. Same-path install-to-game guard & malformed pack_format/invalid version resilience
    """
    from PIL import Image
    import io

    src_dir = tmp_path / "audit_src_1_8"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "pack.mcmeta").write_text(
        json.dumps({"pack": {"pack_format": 1, "description": "Audit Pack"}}),
        encoding="utf-8",
    )
    # 1. Uppercase texture filename (tests Windows NTFS case-only rename!)
    p_upper = src_dir / "assets/minecraft/textures/blocks/cobblestone_mossyOLD.png"
    p_upper.parent.mkdir(parents=True, exist_ok=True)
    p_upper.write_bytes(_png_bytes(16, 16, (100, 120, 100, 255)))

    # 2. Pure white grayscale 1.8 enchant glint -> must become purple-tinted after 1.15+ upgrade!
    p_glint = src_dir / "assets/minecraft/textures/misc/enchanted_item_glint.png"
    p_glint.parent.mkdir(parents=True, exist_ok=True)
    p_glint.write_bytes(_png_bytes(16, 16, (255, 255, 255, 255)))

    # 3. 1.8 particles.png (yields fishing_hook in 1.14 -> moved to entity/fishing/fishing_hook in 26.1)
    p_part = src_dir / "assets/minecraft/textures/particle/particles.png"
    p_part.parent.mkdir(parents=True, exist_ok=True)
    p_part.write_bytes(_png_bytes(128, 128, (200, 180, 90, 255)))

    # 4. 1.8 inventory.png + widgets.png (yields effect_background_small -> 1.21.11 effect_background, slider)
    p_inv = src_dir / "assets/minecraft/textures/gui/container/inventory.png"
    p_inv.parent.mkdir(parents=True, exist_ok=True)
    p_inv.write_bytes(_png_bytes(256, 256, (180, 180, 180, 255)))
    p_wid = src_dir / "assets/minecraft/textures/gui/widgets.png"
    p_wid.write_bytes(_png_bytes(256, 256, (140, 140, 140, 255)))

    # 5. Shield blocking override + moon_phases.png
    p_shield = src_dir / "assets/minecraft/models/item/shield.json"
    p_shield.parent.mkdir(parents=True, exist_ok=True)
    p_shield.write_text(json.dumps({
        "parent": "builtin/entity",
        "overrides": [{"predicate": {"blocking": 1}, "model": "item/shield_blocking"}],
    }), encoding="utf-8")
    p_moon = src_dir / "assets/minecraft/textures/environment/moon_phases.png"
    p_moon.parent.mkdir(parents=True, exist_ok=True)
    p_moon.write_bytes(_png_bytes(64, 32, (230, 230, 255, 255)))

    # Upgrade 1.8.9 -> 26.4
    out_26_4 = tmp_path / "audit_26_4.zip"
    res_up = convert_pack(src_dir, out_26_4, ConversionOptions(from_version="1.8.9", to_version="26.4"))
    assert res_up.success, res_up.error
    assert res_up.validation["status"] == "ready", res_up.validation
    assert res_up.validation["path_warnings"] == []

    with zipfile.ZipFile(out_26_4, "r") as zf:
        names = set(zf.namelist())
        assert "assets/minecraft/textures/block/cobblestone_mossyold.png" in names
        assert "assets/minecraft/textures/block/cobblestone_mossyOLD.png" not in names
        assert "assets/minecraft/textures/entity/fishing/fishing_hook.png" in names
        assert "assets/minecraft/textures/gui/sprites/container/inventory/effect_background.png" in names
        assert "assets/minecraft/items/shield.json" in names
        # Enchant glint must be purple-tinted (B > R > G), NOT raw white (255, 255, 255)!
        glint_im = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/misc/enchanted_glint_item.png")))
        r, g, b, _ = glint_im.convert("RGBA").getpixel((0, 0))
        assert b > r > g, f"Expected 1.15+ purple tint, got {(r, g, b)}"

    # Downgrade 26.4 -> 1.8.9
    out_back = tmp_path / "audit_back_1_8_9.zip"
    res_dn = convert_pack(out_26_4, out_back, ConversionOptions(from_version="auto", to_version="1.8.9"))
    assert res_dn.success, res_dn.error
    assert inspect_pack(out_back).detected_version == "1.8.9"
    with zipfile.ZipFile(out_back, "r") as zf:
        names = set(zf.namelist())
        assert not any("celestial/" in n for n in names)
        assert "assets/minecraft/textures/gui/slider.png" not in names
        shield_m = json.loads(zf.read("assets/minecraft/models/item/shield.json").decode("utf-8"))
        assert shield_m["overrides"][0]["predicate"].get("blocking") == 1

    # Invalid target version returns clean ConversionResult(success=False) instead of crashing
    bad_res = convert_pack(src_dir, tmp_path / "bad.zip", ConversionOptions(from_version="1.8.9", to_version="99.99"))
    assert bad_res.success is False and bad_res.error

    # Same-path install-to-game must NEVER delete the source pack
    client = TestClient(app)
    r_same = client.post(
        "/api/install-to-game",
        json={"pack_path": str(out_26_4), "minecraft_resourcepacks_dir": str(out_26_4.parent)},
    )
    assert r_same.status_code == 200 and r_same.json()["ok"] is True
    assert out_26_4.is_file()


def test_desktop_bridge_has_no_recursive_non_callable_attributes():
    """Prevent pywebview js_api recursive introspection freeze on DesktopBridge (e.g. bridge.window)."""
    import inspect
    from app.main import DesktopBridge

    bridge = DesktopBridge()
    public_attrs = [name for name in dir(bridge) if not name.startswith("_")]
    assert set(public_attrs) == {"get_environment_info", "set_window_theme", "consume_dropped_paths"}
    for name in public_attrs:
        val = getattr(bridge, name)
        assert inspect.ismethod(val) or inspect.isfunction(val), (
            f"DesktopBridge.{name} must be a plain method (non-callable objects trigger pywebview CLR recursion!)"
        )
    info = bridge.get_environment_info()
    assert "webview_cache" in info and "platform" in info

    # Verify consume_dropped_paths pops paths cleanly without mangling '%' chars
    try:
        from webview.dom import _dnd_state

        _dnd_state["paths"].clear()
        _dnd_state["paths"].append(("100%_pack.zip", r"D:\Packs\100%_pack.zip"))
        assert bridge.consume_dropped_paths() == [r"D:\Packs\100%_pack.zip"]
        assert bridge.consume_dropped_paths() == []
    except ImportError:
        pass


def test_api_upload_and_dialog_ui_thread_marshalling(tmp_path: Path):
    """Verify /api/upload works end-to-end and WinForms dialogs marshal onto the owning STA UI thread."""
    from app.server import UPLOAD_DIR, _run_on_desktop_ui_thread

    src_zip = _create_mega_legacy_1_8_zip(tmp_path / "uploaded_pack.zip")
    client = TestClient(app)
    with open(src_zip, "rb") as f:
        resp = client.post("/api/upload", files={"file": ("MyPack.zip", f, "application/zip")})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["name"] == "MyPack"
    assert data["detected_version"] == "1.8.9"
    uploaded_path = Path(data["path"])
    assert uploaded_path.is_file()
    assert uploaded_path.parent.resolve() == UPLOAD_DIR.resolve()
    uploaded_path.unlink(missing_ok=True)

    # Verify _run_on_desktop_ui_thread invokes via native.Invoke when InvokeRequired=True
    invoked = []

    class FakeNative:
        InvokeRequired = True

        def Invoke(self, action):  # noqa: N802
            invoked.append(True)
            action()

    class FakeWindow:
        native = FakeNative()

    if hasattr(FakeWindow, "native"):
        # Note: on Windows, pythonnet's System.Action wraps the callback; if pythonnet is available, run directly
        try:
            import clr  # noqa: F401
            res = _run_on_desktop_ui_thread(FakeWindow(), lambda: ["C:/fake/pack.zip"])
            assert invoked == [True]
            assert res == ["C:/fake/pack.zip"]
        except ImportError:
            pass


def test_redstone_dust_1_8_to_1_21_and_back_plus_portal_and_tropical_fish(tmp_path: Path):
    """Verify 1.8.9 redstone_dust_cross/line/overlays -> 1.9+/1.21+ dot/line0/line1/overlay and back."""
    pack_dir = tmp_path / "rs_pack_1_8"
    blocks_dir = pack_dir / "assets/minecraft/textures/blocks"
    items_dir = pack_dir / "assets/minecraft/textures/items"
    blocks_dir.mkdir(parents=True)
    items_dir.mkdir(parents=True)
    (pack_dir / "pack.mcmeta").write_text(
        json.dumps({"pack": {"pack_format": 1, "description": "Redstone 1.8.9"}}),
        encoding="utf-8",
    )

    # Create exact Dewier-style 16x16 horizontal line + cross + blank overlays
    cross = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    for y in range(16):
        for x in (7, 8):
            cross.putpixel((x, y), (255, 255, 255, 255))
    for x in range(16):
        for y in (7, 8):
            cross.putpixel((x, y), (255, 255, 255, 255))
    for y in (6, 9):
        for x in (6, 7, 8, 9):
            cross.putpixel((x, y), (255, 255, 255, 255))
    cross.save(blocks_dir / "redstone_dust_cross.png")

    line = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    for x in range(16):
        for y in (7, 8):
            line.putpixel((x, y), (255, 255, 255, 255))
    line.save(blocks_dir / "redstone_dust_line.png")

    empty = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    empty.save(blocks_dir / "redstone_dust_cross_overlay.png")
    empty.save(blocks_dir / "redstone_dust_line_overlay.png")

    # Portal & clownfish rename regressions
    (blocks_dir / "portal.png").write_bytes(_png_bytes(16, 16, (160, 40, 220, 255)))
    (items_dir / "fish_clownfish_raw.png").write_bytes(_png_bytes(16, 16, (255, 130, 30, 255)))

    # 1. Upgrade 1.8.9 -> 1.21.1
    out_121 = tmp_path / "rs_1_21_1.zip"
    res = convert_pack(pack_dir, out_121, ConversionOptions(from_version="1.8.9", to_version="1.21.1"))
    assert res.success, res.error
    assert res.validation["status"] == "ready", res.validation

    with zipfile.ZipFile(out_121) as zf:
        names = set(zf.namelist())
        assert "assets/minecraft/textures/block/redstone_dust_dot.png" in names
        assert "assets/minecraft/textures/block/redstone_dust_line0.png" in names
        assert "assets/minecraft/textures/block/redstone_dust_line1.png" in names
        assert "assets/minecraft/textures/block/redstone_dust_overlay.png" in names
        assert "assets/minecraft/textures/block/redstone_dust_cross.png" not in names
        assert "assets/minecraft/textures/block/redstone_dust_line.png" not in names
        assert "assets/minecraft/textures/block/nether_portal.png" in names
        assert "assets/minecraft/textures/item/tropical_fish.png" in names

        dot = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/block/redstone_dust_dot.png"))).convert("RGBA")
        # Must crop center [5..11, 5..11], NOT keep full 16x16 cross arms!
        assert dot.getbbox() == (5, 5, 11, 11), f"Unexpected dot bbox: {dot.getbbox()}"

        l0 = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/block/redstone_dust_line0.png"))).convert("RGBA")
        l1 = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/block/redstone_dust_line1.png"))).convert("RGBA")
        # Must be rotated 90° to VERTICAL (x=7..8, y=0..15)!
        assert l0.getbbox() == (7, 0, 9, 16), f"Unexpected line0 bbox: {l0.getbbox()}"
        assert l1.getbbox() == (7, 0, 9, 16), f"Unexpected line1 bbox: {l1.getbbox()}"

        ov = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/block/redstone_dust_overlay.png"))).convert("RGBA")
        assert ov.getbbox() is None  # Blank overlay preserved to suppress vanilla sparkles!

    # 2. Downgrade back 1.21.1 -> 1.8.9
    out_back = tmp_path / "rs_back_1_8_9.zip"
    res_b = convert_pack(out_121, out_back, ConversionOptions(from_version="1.21.1", to_version="1.8.9"))
    assert res_b.success, res_b.error
    with zipfile.ZipFile(out_back) as zf:
        bnames = set(zf.namelist())
        assert "assets/minecraft/textures/blocks/redstone_dust_cross.png" in bnames
        assert "assets/minecraft/textures/blocks/redstone_dust_line.png" in bnames
        assert "assets/minecraft/textures/blocks/redstone_dust_dot.png" not in bnames
        assert "assets/minecraft/textures/blocks/portal.png" in bnames
        assert "assets/minecraft/textures/items/fish_clownfish_raw.png" in bnames
        line_b = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/blocks/redstone_dust_line.png"))).convert("RGBA")
        assert line_b.getbbox() == (0, 7, 16, 9), f"Expected horizontal line back, got {line_b.getbbox()}"


def test_folder_import_assets_subfolder_recovery_and_readonly_files(tmp_path: Path):
    """Verify folder import recovers if user picks assets/ or assets/minecraft/ and survives Read-Only files."""
    import os

    pack_dir = tmp_path / "MyFolderPack"
    tex_dir = pack_dir / "assets/minecraft/textures/blocks"
    tex_dir.mkdir(parents=True)
    mcmeta_p = pack_dir / "pack.mcmeta"
    mcmeta_p.write_text(json.dumps({"pack": {"pack_format": 1, "description": "Folder Pack"}}), encoding="utf-8")
    tex_p = tex_dir / "brick.png"
    tex_p.write_bytes(_png_bytes(16, 16, (180, 70, 50, 255)))

    # 1. Selecting inner assets/ subfolder auto-steps up to parent pack root
    info_assets = inspect_pack(pack_dir / "assets")
    assert info_assets.has_pack_mcmeta is True
    assert Path(info_assets.path).resolve() == pack_dir.resolve()
    assert info_assets.detected_version in ("1.7.10", "1.8.9")

    # 2. Selecting inner assets/minecraft/ subfolder also auto-steps up cleanly
    info_mc = inspect_pack(pack_dir / "assets" / "minecraft")
    assert info_mc.has_pack_mcmeta is True
    assert Path(info_mc.path).resolve() == pack_dir.resolve()

    # 3. Read-only pack.mcmeta & textures in imported folder must NOT cause PermissionError during conversion
    os.chmod(mcmeta_p, 0o444)
    os.chmod(tex_p, 0o444)
    try:
        out_zip = tmp_path / "folder_ro_out.zip"
        res = convert_pack(pack_dir / "assets", out_zip, ConversionOptions(from_version="auto", to_version="1.21.1"))
        assert res.success, res.error
        assert res.validation["status"] == "ready", res.validation
        with zipfile.ZipFile(out_zip) as zf:
            names = set(zf.namelist())
            assert "pack.mcmeta" in names
            assert "assets/minecraft/textures/block/bricks.png" in names
    finally:
        os.chmod(mcmeta_p, 0o666)
        os.chmod(tex_p, 0o666)


def test_p0_optifine_sky_and_anim_properties_sanitization(tmp_path: Path):
    """Verify P0: sky source=/blend=/omitted-source/root-relocation and anim from=/to= path rewriting."""
    pack_dir = tmp_path / "optifine_p0_1_8"
    sky_dir = pack_dir / "assets/minecraft/mcpatcher/sky"
    anim_dir = pack_dir / "assets/minecraft/mcpatcher/anim"
    sky_dir.mkdir(parents=True)
    anim_dir.mkdir(parents=True)
    (pack_dir / "pack.mcmeta").write_text(
        json.dumps({"pack": {"pack_format": 1, "description": "Sky P0 Pack"}}),
        encoding="utf-8",
    )

    # Misplaced sky/*.properties directly in sky/ (not sky/world0/) with uppercase/spaces/parens
    (sky_dir / "Night Sky (1).png").write_bytes(_png_bytes(64, 32, (20, 30, 80, 255)))
    (sky_dir / "Sky1.properties").write_text(
        "startFadeIn=18:00\nendFadeIn=19:00\nendFadeOut=24:00\nblend=ADD\nsource=./Night Sky (1).png\n",
        encoding="utf-8",
    )

    # Omitted source= with matching sibling Sky2.png
    (sky_dir / "Sky2.png").write_bytes(_png_bytes(64, 32, (120, 180, 255, 255)))
    (sky_dir / "Sky2.properties").write_text(
        "startFadeIn=5:30\nendFadeIn=6:00\nendFadeOut=18:00\nblend=REPLACE\n",
        encoding="utf-8",
    )

    # Explicit mcpatcher/ path with uppercase + spaces
    (sky_dir / "Cloud (Day).png").write_bytes(_png_bytes(64, 32, (240, 240, 255, 255)))
    (sky_dir / "Sky3.properties").write_text(
        "startFadeIn=6:00\nendFadeIn=7:00\nendFadeOut=24:00\nsource=mcpatcher/sky/world0/Cloud (Day).png\n",
        encoding="utf-8",
    )

    # Non-sliced block anim property: from= & to= must both be migrated/sanitized
    (anim_dir / "Lava Anim (HD).png").write_bytes(_png_bytes(16, 32, (255, 100, 20, 255)))
    (anim_dir / "custom_portal.properties").write_text(
        "from=./Lava Anim (HD).png\nto=textures/blocks/portal.png\nx=0\ny=0\nw=16\nh=16\nduration=2\n",
        encoding="utf-8",
    )

    out_121 = tmp_path / "optifine_p0_1_21_1.zip"
    res = convert_pack(pack_dir, out_121, ConversionOptions(from_version="1.8.9", to_version="1.21.1"))
    assert res.success, res.error
    assert res.validation["status"] == "ready", res.validation

    with zipfile.ZipFile(out_121) as zf:
        names = set(zf.namelist())
        # Misplaced sky/ root files relocated cleanly into optifine/sky/world0/
        assert "assets/minecraft/optifine/sky/world0/night_sky_1.png" in names
        assert "assets/minecraft/optifine/sky/world0/sky1.properties" in names
        assert "assets/minecraft/optifine/sky/world0/sky2.png" in names
        assert "assets/minecraft/optifine/sky/world0/sky2.properties" in names
        assert "assets/minecraft/optifine/sky/world0/cloud_day.png" in names
        assert "assets/minecraft/optifine/sky/world0/sky3.properties" in names

        s1 = zf.read("assets/minecraft/optifine/sky/world0/sky1.properties").decode("utf-8")
        assert "source=./night_sky_1.png" in s1
        assert "blend=add" in s1
        assert "endFadeOut=24:00" in s1  # Valid 24:00 preserved untouched!
        assert "startFadeOut=" not in s1  # Valid omitted startFadeOut not mangled!

        s2 = zf.read("assets/minecraft/optifine/sky/world0/sky2.properties").decode("utf-8")
        assert "source=./sky2.png" in s2
        assert "blend=replace" in s2

        s3 = zf.read("assets/minecraft/optifine/sky/world0/sky3.properties").decode("utf-8")
        assert "source=optifine/sky/world0/cloud_day.png" in s3

        ap = zf.read("assets/minecraft/optifine/anim/custom_portal.properties").decode("utf-8")
        assert "from=./lava_anim_hd.png" in ap
        assert "to=textures/block/nether_portal.png" in ap


def test_p1_optifine_anim_dynamic_hud_to_native_1_20_2_sprites(tmp_path: Path):
    """Verify P1: OptiFine anim/*.properties for widgets/icons convert into native 1.20.2+ sprite animations."""
    pack_dir = tmp_path / "hud_anim_1_8"
    gui_dir = pack_dir / "assets/minecraft/textures/gui"
    anim_dir = pack_dir / "assets/minecraft/mcpatcher/anim"
    gui_dir.mkdir(parents=True)
    anim_dir.mkdir(parents=True)
    (pack_dir / "pack.mcmeta").write_text(
        json.dumps({"pack": {"pack_format": 1, "description": "Dynamic HUD Pack"}}),
        encoding="utf-8",
    )

    # 2x HD (512x512) widgets.png + 1x (256x256) icons.png
    widgets = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    widgets.paste(Image.new("RGBA", (364, 44), (40, 40, 50, 255)), (0, 0))      # hotbar
    widgets.paste(Image.new("RGBA", (400, 40), (90, 90, 100, 255)), (0, 132))   # button
    widgets.save(gui_dir / "widgets.png")

    icons = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    icons.paste(Image.new("RGBA", (15, 15), (255, 255, 255, 255)), (0, 0))      # crosshair
    icons.save(gui_dir / "icons.png")

    # 1. 2x HD RGB Hotbar strip (4 frames: 364 x 176) with uppercase/spaces/parens filename
    hotbar_strip = Image.new("RGBA", (364, 44 * 4), (0, 0, 0, 0))
    colors = [(255, 40, 40, 255), (40, 255, 40, 255), (40, 80, 255, 255), (255, 220, 40, 255)]
    for i, c in enumerate(colors):
        hotbar_strip.paste(Image.new("RGBA", (364, 44), c), (0, i * 44))
    hotbar_strip.save(anim_dir / "Hotbar RGB (1).png")
    (anim_dir / "Hotbar RGB (1).properties").write_text(
        "from=./Hotbar RGB (1).png\nto=textures/gui/widgets.png\nx=0\ny=0\nw=364\nh=44\nduration=2\ninterpolate=true\n",
        encoding="utf-8",
    )

    # 2. 2x HD animated button (2 frames: 400 x 80) with custom tile.N + duration.N -> must preserve nine_slice!
    btn_strip = Image.new("RGBA", (400, 40 * 2), (0, 0, 0, 0))
    btn_strip.paste(Image.new("RGBA", (400, 40), (100, 120, 240, 255)), (0, 0))
    btn_strip.paste(Image.new("RGBA", (400, 40), (160, 190, 255, 255)), (0, 40))
    btn_strip.save(anim_dir / "btn_glow.png")
    (anim_dir / "btn_glow.properties").write_text(
        "from=./btn_glow.png\nto=textures/gui/widgets.png\nx=0\ny=132\nw=400\nh=40\nduration=3\ntile.0=0\ntile.1=1\nduration.1=6\n",
        encoding="utf-8",
    )

    # 3. 1x square animated crosshair (3 frames: 15 x 45)
    cross_strip = Image.new("RGBA", (15, 15 * 3), (0, 0, 0, 0))
    for i, c in enumerate([(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255)]):
        cross_strip.paste(Image.new("RGBA", (15, 15), c), (0, i * 15))
    cross_strip.save(anim_dir / "crosshair_anim.png")
    (anim_dir / "crosshair_anim.properties").write_text(
        "from=./crosshair_anim.png\nto=minecraft:textures/gui/icons.png\nx=0\ny=0\nw=15\nh=15\n",
        encoding="utf-8",
    )

    out_121 = tmp_path / "hud_anim_1_21_1.zip"
    res = convert_pack(pack_dir, out_121, ConversionOptions(from_version="1.8.9", to_version="1.21.1"))
    assert res.success, res.error
    assert res.validation["status"] == "ready", res.validation

    with zipfile.ZipFile(out_121) as zf:
        names = set(zf.namelist())
        # Hotbar sprite: 364x176 strip + width/height/frametime/interpolate
        hb_im = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/gui/sprites/hud/hotbar.png"))).convert("RGBA")
        assert hb_im.size == (364, 176)
        assert hb_im.getpixel((10, 10)) == (255, 40, 40, 255)
        assert hb_im.getpixel((10, 44 + 10)) == (40, 255, 40, 255)
        assert hb_im.getpixel((10, 88 + 10)) == (40, 80, 255, 255)
        hb_meta = json.loads(zf.read("assets/minecraft/textures/gui/sprites/hud/hotbar.png.mcmeta").decode("utf-8"))
        assert hb_meta["animation"]["width"] == 364
        assert hb_meta["animation"]["height"] == 44
        assert hb_meta["animation"]["frametime"] == 2
        assert hb_meta["animation"]["interpolate"] is True

        # Button sprite: 400x80 strip + BOTH nine_slice gui.scaling AND animation frames!
        btn_im = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/gui/sprites/widget/button.png"))).convert("RGBA")
        assert btn_im.size == (400, 80)
        btn_meta = json.loads(zf.read("assets/minecraft/textures/gui/sprites/widget/button.png.mcmeta").decode("utf-8"))
        assert btn_meta["gui"]["scaling"]["type"] == "nine_slice"
        assert btn_meta["animation"]["width"] == 400
        assert btn_meta["animation"]["height"] == 40
        assert btn_meta["animation"]["frametime"] == 3
        assert btn_meta["animation"]["frames"] == [0, {"index": 1, "time": 6}]

        # Crosshair sprite: 15x45 square strip (no redundant width/height)
        cr_im = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/gui/sprites/hud/crosshair.png"))).convert("RGBA")
        assert cr_im.size == (15, 45)
        cr_meta = json.loads(zf.read("assets/minecraft/textures/gui/sprites/hud/crosshair.png.mcmeta").decode("utf-8"))
        assert cr_meta["animation"]["frametime"] == 1
        assert "width" not in cr_meta["animation"]

        # Obsolete .properties targeting deleted widgets.png / icons.png should be cleaned up
        assert "assets/minecraft/optifine/anim/hotbar_rgb_1.properties" not in names
        assert "assets/minecraft/optifine/anim/btn_glow.properties" not in names
        assert "assets/minecraft/optifine/anim/crosshair_anim.properties" not in names

    # 4. Standalone anim-only pack (1.16.5 -> 26.3, NO widgets.png in pack!)
    standalone = tmp_path / "standalone_anim_1_16"
    s_anim = standalone / "assets/minecraft/optifine/anim"
    s_anim.mkdir(parents=True)
    (standalone / "pack.mcmeta").write_text(
        json.dumps({"pack": {"pack_format": 6, "description": "Anim-only 1.16.5"}}),
        encoding="utf-8",
    )
    s_strip = Image.new("RGBA", (182, 22 * 3), (0, 200, 255, 255))
    s_strip.save(s_anim / "rgb_bar.png")
    (s_anim / "rgb_bar.properties").write_text(
        "from=./rgb_bar.png\nto=textures/gui/widgets.png\nx=0\ny=0\nw=182\nh=22\nduration=2\n",
        encoding="utf-8",
    )
    out_263 = tmp_path / "standalone_anim_26_3.zip"
    res2 = convert_pack(standalone, out_263, ConversionOptions(from_version="1.16.5", to_version="26.3"))
    assert res2.success and res2.validation["status"] == "ready", res2
    with zipfile.ZipFile(out_263) as zf:
        im2 = Image.open(io.BytesIO(zf.read("assets/minecraft/textures/gui/sprites/hud/hotbar.png")))
        assert im2.size == (182, 66)
        m2 = json.loads(zf.read("assets/minecraft/textures/gui/sprites/hud/hotbar.png.mcmeta").decode("utf-8"))
        assert m2["animation"] == {"frametime": 2, "width": 182, "height": 22}


def test_backend_socket_bind_and_early_failure_reporting():
    """Verify _bind_local_socket binds cleanly and _wait_for_server fails fast with real backend error."""
    import threading
    from app.main import _bind_local_socket, _wait_for_server

    sock, port = _bind_local_socket("127.0.0.1", None)
    try:
        assert isinstance(port, int) and port > 0
    finally:
        sock.close()

    done = threading.Event()
    done.set()
    errs = ["OSError: [WinError 10013] simulated permission error"]
    t0 = time.perf_counter()
    ok, detail = _wait_for_server("127.0.0.1", port, timeout=15.0, server_done=done, server_errors=errs)
    elapsed = time.perf_counter() - t0
    assert ok is False
    assert detail and "WinError 10013" in detail
    assert elapsed < 1.0, f"Expected immediate fail-fast, waited {elapsed:.2f}s"
