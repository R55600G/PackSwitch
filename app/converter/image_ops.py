"""High-DPI / HD-safe Pillow texture transformations for Minecraft 1.7 – 26.4.

Supports arbitrary resolutions (16x, 32x, 64x, 128x, 256x, 512x, non-power-of-two)
and all PNG color modes safely by normalizing to RGBA before compositing.
"""

from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image

from .io_utils import read_json_lenient, read_text_tolerant, write_json_strict


def _open_rgba(path: Path) -> Image.Image | None:
    try:
        with Image.open(path) as im:
            return im.convert("RGBA")
    except Exception:
        return None


def _save_png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")


def _is_fully_transparent(img: Image.Image) -> bool:
    alpha = img.getchannel("A")
    return alpha.getbbox() is None


def _apply_op(img: Image.Image, op: Any) -> Image.Image:
    if isinstance(op, str):
        if op == "mirror_v":
            return img.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if op == "mirror_h":
            return img.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if op == "rotate90":
            # Java AWT quadrantRotate(1) = 90° clockwise = Pillow ROTATE_270
            return img.transpose(Image.Transpose.ROTATE_270)
        if op == "rotate180":
            return img.transpose(Image.Transpose.ROTATE_180)
        if op == "rotate270":
            # Java AWT quadrantRotate(3) = 270° clockwise (90° CCW) = Pillow ROTATE_90
            return img.transpose(Image.Transpose.ROTATE_90)
        if op == "square":
            w, h = img.size
            dim = max(w, h)
            canvas = Image.new("RGBA", (dim, dim), (0, 0, 0, 0))
            canvas.paste(img, ((dim - w) // 2, (dim - h) // 2))
            return canvas
        return img

    if isinstance(op, dict):
        kind = op.get("type")
        if kind == "flip_frame_axis":
            frames = max(1, int(op.get("frames", 1)))
            w, h = img.size
            fw = max(1, w // frames)
            canvas = Image.new("RGBA", (fw, h * frames), (0, 0, 0, 0))
            for idx in range(frames):
                sub = img.crop((idx * fw, 0, (idx + 1) * fw, h))
                canvas.paste(sub, (0, idx * h))
            return canvas
        if kind == "extend":
            src_w, src_h, tx, ty, tw, th = op["params"]
            iw, ih = img.size
            out_w = max(1, round(tw * iw / src_w))
            out_h = max(1, round(th * ih / src_h))
            dx = round(tx * iw / src_w)
            dy = round(ty * ih / src_h)
            canvas = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
            canvas.paste(img, (dx, dy))
            return canvas
    return img


def _crop_scaled(img: Image.Image, box: list[int]) -> Image.Image:
    """Crop [x, y, w, h, total_w, total_h] proportionally from img."""
    bx, by, bw, bh, tw, th = box
    iw, ih = img.size
    x1 = round(bx * iw / tw)
    y1 = round(by * ih / th)
    x2 = round((bx + bw) * iw / tw)
    y2 = round((by + bh) * ih / th)
    # Clamp safely
    x1 = max(0, min(iw, x1))
    y1 = max(0, min(ih, y1))
    x2 = max(x1 + 1 if x1 < iw else x1, min(iw, x2))
    y2 = max(y1 + 1 if y1 < ih else y1, min(ih, y2))
    return img.crop((x1, y1, x2, y2))


def run_slicer_spec(
    pack_root: Path,
    entries: list[dict[str, Any]],
    skip_empty_sprites: bool = True,
    overwrite: bool = False,
) -> dict[str, int]:
    """Execute a Mojang-style slicer specification (supports Simple & Multipart outputs)."""
    stats = {"sheets_processed": 0, "sprites_created": 0, "skipped_empty": 0}

    for entry in entries:
        src_path = pack_root / entry["input"]
        if not src_path.is_file():
            # Optional fallback inputs (e.g. 26.2 static bed parts from any existing bed color)
            for fb in entry.get("fallback_inputs", []):
                cand = pack_root / fb
                if cand.is_file():
                    src_path = cand
                    break
            else:
                continue

        src_img = _open_rgba(src_path)
        if src_img is None:
            continue

        iw, ih = src_img.size
        if iw <= 0 or ih <= 0:
            continue

        stats["sheets_processed"] += 1
        created_any = False

        for out_spec in entry.get("outputs", []):
            out_path = pack_root / out_spec["output"]
            if out_path.exists() and not overwrite:
                continue

            if out_spec.get("multipart"):
                out_bw, out_bh = out_spec["size"]
                base_w, base_h = out_spec["base"]
                canvas_w = max(1, round(out_bw * iw / base_w))
                canvas_h = max(1, round(out_bh * ih / base_h))
                out_img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
                for part in out_spec["parts"]:
                    sub = _crop_scaled(src_img, part["box"])
                    for op in part.get("ops", []):
                        sub = _apply_op(sub, op)
                    ox, oy = part.get("offset", [0, 0])
                    p_tw, p_th = part["box"][4], part["box"][5]
                    dx = round(ox * iw / p_tw)
                    dy = round(oy * ih / p_th)
                    out_img.paste(sub, (dx, dy), sub)
            else:
                out_img = _crop_scaled(src_img, out_spec["box"])
                for op in out_spec.get("ops", []):
                    out_img = _apply_op(out_img, op)

            if skip_empty_sprites and _is_fully_transparent(out_img):
                stats["skipped_empty"] += 1
                continue

            _save_png(out_img, out_path)
            created_any = True
            stats["sprites_created"] += 1

            if "metadata" in out_spec:
                meta_path = out_path.with_name(out_path.name + ".mcmeta")
                if not meta_path.exists() or overwrite:
                    write_json_strict(meta_path, out_spec["metadata"])

        if entry.get("delete_source") and created_any:
            try:
                src_path.unlink(missing_ok=True)
                meta = src_path.with_name(src_path.name + ".mcmeta")
                if meta.exists():
                    meta.unlink(missing_ok=True)
            except OSError:
                pass

    return stats


def run_clips_1_20_2(pack_root: Path, clips: list[dict[str, Any]]) -> int:
    """Clip container backgrounds cleanly for 1.20.2+ (matching Mojang Slicer)."""
    count = 0
    for item in clips:
        src = pack_root / item["input"]
        dst = pack_root / item["output"]
        if not src.is_file():
            continue
        img = _open_rgba(src)
        if img is None:
            continue
        iw, ih = img.size
        bx, by, bw, bh, tw, th = item["box"]
        x1 = max(0, round(bx * iw / tw))
        y1 = max(0, round(by * ih / th))
        x2 = min(iw, round((bx + bw) * iw / tw))
        y2 = min(ih, round((by + bh) * ih / th))
        sub = img.crop((x1, y1, x2, y2))
        canvas = Image.new("RGBA", (iw, ih), (0, 0, 0, 0))
        canvas.paste(sub, (x1, y1))
        _save_png(canvas, dst)
        if src != dst and src.exists():
            src.unlink(missing_ok=True)
        count += 1
    return count


def run_reverse_stitch(
    pack_root: Path,
    entries: list[dict[str, Any]],
    delete_sprites: bool = False,
) -> dict[str, int]:
    """Reverse-stitch sliced sprites back into monolithic atlas sheets for downgrading."""
    stats = {"sheets_rebuilt": 0, "sprites_stitched": 0}

    for entry in entries:
        outputs = [o for o in entry.get("outputs", []) if not o.get("multipart")]
        if not outputs:
            continue
        existing = []
        for out_spec in outputs:
            p = pack_root / out_spec["output"]
            if p.is_file():
                existing.append((p, out_spec))
        if not existing:
            continue

        # Determine base dimensions from the first output's box
        _, first_spec = existing[0]
        base_w, base_h = first_spec["box"][4], first_spec["box"][5]

        # Infer resolution scale factor from highest-res existing sprite
        scale = 1.0
        loaded: list[tuple[Path, dict[str, Any], Image.Image]] = []
        for p, spec in existing:
            im = _open_rgba(p)
            if im is None:
                continue
            bx, by, bw, bh, tw, th = spec["box"]
            if bw > 0 and bh > 0 and tw == base_w and th == base_h:
                s_cand = max(im.width / bw, im.height / bh)
                if s_cand > scale:
                    scale = s_cand
            loaded.append((p, spec, im))
        if not loaded:
            continue

        # Round scale cleanly if close to integer
        if abs(scale - round(scale)) < 0.05 and round(scale) >= 1:
            scale = float(round(scale))

        dst_path = pack_root / entry["input"]
        canvas_w = max(1, round(base_w * scale))
        canvas_h = max(1, round(base_h * scale))

        if dst_path.is_file():
            existing_sheet = _open_rgba(dst_path)
            if existing_sheet is not None:
                if existing_sheet.size != (canvas_w, canvas_h):
                    existing_sheet = existing_sheet.resize((canvas_w, canvas_h), Image.Resampling.NEAREST)
                canvas = existing_sheet
            else:
                canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        else:
            canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))

        for p, spec, im in loaded:
            bx, by, bw, bh, tw, th = spec["box"]
            tx = round(bx * canvas_w / tw)
            ty = round(by * canvas_h / th)
            dw = max(1, round(bw * canvas_w / tw))
            dh = max(1, round(bh * canvas_h / th))
            if im.size != (dw, dh):
                im = im.resize((dw, dh), Image.Resampling.NEAREST)
            canvas.paste(im, (tx, ty))
            stats["sprites_stitched"] += 1
            if delete_sprites:
                p.unlink(missing_ok=True)
                m = p.with_name(p.name + ".mcmeta")
                if m.exists():
                    m.unlink(missing_ok=True)

        _save_png(canvas, dst_path)
        stats["sheets_rebuilt"] += 1

    return stats


def _copy_rect(
    src: Image.Image,
    dst: Image.Image,
    base_sw: int,
    base_sh: int,
    base_dw: int,
    base_dh: int,
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    dx: int,
    dy: int,
    flip: str | None = None,
) -> None:
    """Proportional rectangle copy with optional flip ('v', 'h', '180')."""
    sw, sh = src.size
    dw, dh = dst.size
    sx1 = round(x1 * sw / base_sw)
    sy1 = round(y1 * sh / base_sh)
    sx2 = round(x2 * sw / base_sw)
    sy2 = round(y2 * sh / base_sh)
    if sx2 <= sx1 or sy2 <= sy1:
        return
    part = src.crop((sx1, sy1, sx2, sy2))
    if flip == "v":
        part = part.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    elif flip == "h":
        part = part.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    elif flip == "180":
        part = part.transpose(Image.Transpose.ROTATE_180)

    tx = round(dx * dw / base_dw)
    ty = round(dy * dh / base_dh)
    tw = max(1, round((x2 - x1) * dw / base_dw))
    th = max(1, round((y2 - y1) * dh / base_dh))
    if part.size != (tw, th):
        part = part.resize((tw, th), Image.Resampling.NEAREST)
    dst.paste(part, (tx, ty))


# ---------------------------------------------------------------------------
# 1.8 <-> 1.9: Compass / Clock strip splitting & Offhand hotbar slot
# ---------------------------------------------------------------------------

def convert_compass_clock_forwards(pack_root: Path, item_dir_name: str = "item") -> int:
    """Slice 1.8 vertical compass.png (32 frames) & clock.png (64 frames) strips into separate PNGs."""
    items_dir = pack_root / "assets" / "minecraft" / "textures" / item_dir_name
    if not items_dir.is_dir():
        return 0
    created = 0
    for base_name, default_frames in (("compass", 32), ("clock", 64)):
        strip_path = items_dir / f"{base_name}.png"
        if not strip_path.is_file():
            continue
        im = _open_rgba(strip_path)
        if im is None:
            continue
        w, h = im.size
        if w <= 0 or h < w * 2:
            continue  # Not an animation strip
        frames = h // w
        if frames < 2:
            continue
        # Only slice if frame count is plausible
        for i in range(frames):
            frame_img = im.crop((0, i * w, w, (i + 1) * w))
            out_name = f"{base_name}_{i:02d}.png"
            _save_png(frame_img, items_dir / out_name)
            created += 1
        meta = items_dir / f"{base_name}.png.mcmeta"
        if meta.exists():
            meta.unlink(missing_ok=True)
    return created


def convert_compass_clock_backwards(pack_root: Path, item_dir_name: str = "items") -> int:
    """Combine 1.9+ compass_00..31.png / clock_00..63.png back into vertical strips for <= 1.8."""
    items_dir = pack_root / "assets" / "minecraft" / "textures" / item_dir_name
    if not items_dir.is_dir():
        return 0
    rebuilt = 0
    for base_name, count in (("compass", 32), ("clock", 64)):
        frame_paths = [items_dir / f"{base_name}_{i:02d}.png" for i in range(count)]
        existing = [p for p in frame_paths if p.is_file()]
        if len(existing) < 4:
            continue
        first = _open_rgba(existing[0])
        if first is None:
            continue
        fw, fh = first.size
        strip = Image.new("RGBA", (fw, fh * count), (0, 0, 0, 0))
        for i, p in enumerate(frame_paths):
            if p.is_file():
                fim = _open_rgba(p)
                if fim is not None:
                    if fim.size != (fw, fh):
                        fim = fim.resize((fw, fh), Image.Resampling.NEAREST)
                    strip.paste(fim, (0, i * fh))
        _save_png(strip, items_dir / f"{base_name}.png")
        for p in existing:
            p.unlink(missing_ok=True)
            m = p.with_name(p.name + ".mcmeta")
            if m.exists():
                m.unlink(missing_ok=True)
        rebuilt += 1
    return rebuilt


def create_offhand_slots_1_9(pack_root: Path) -> bool:
    """Add 1.9 offhand hotbar frames to a 1.8 widgets.png matching the pack's own hotbar style."""
    widgets_path = pack_root / "assets" / "minecraft" / "textures" / "gui" / "widgets.png"
    if not widgets_path.is_file():
        return False
    src = _open_rgba(widgets_path)
    if src is None:
        return False

    # Check if offhand area already has content (already 1.9+)
    existing_offhand = _crop_scaled(src, [24, 22, 29, 24, 256, 256])
    if not _is_fully_transparent(existing_offhand):
        return False

    dst = src.copy()
    w, h = dst.size
    # Clear offhand left (24,22,29,24) and right (53,22,29,24)
    for ox in (24, 53):
        x1, y1 = round(ox * w / 256), round(22 * h / 256)
        x2, y2 = round((ox + 29) * w / 256), round(46 * h / 256)
        clear = Image.new("RGBA", (max(1, x2 - x1), max(1, y2 - y1)), (0, 0, 0, 0))
        dst.paste(clear, (x1, y1))

    # Left offhand slot: left 11px + right 11px of hotbar placed at x=24, y=23
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 0, 11, 22, 24, 23)
    _copy_rect(src, dst, 256, 256, 256, 256, 171, 0, 182, 22, 35, 23)
    # Right offhand slot: placed at x=60, y=23
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 0, 11, 22, 60, 23)
    _copy_rect(src, dst, 256, 256, 256, 256, 171, 0, 182, 22, 71, 23)

    _save_png(dst, widgets_path)
    return True


def _transform_square_frames(img: Image.Image, fn: Any) -> Image.Image:
    """Apply a per-frame transform cleanly to either a single square image or a vertical animation strip."""
    w, h = img.size
    if w > 0 and h > w and h % w == 0:
        frames = h // w
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        for i in range(frames):
            sub = img.crop((0, i * w, w, (i + 1) * w))
            out.paste(fn(sub), (0, i * w))
        return out
    return fn(img)


def _crop_center_dot_frame(frame: Image.Image) -> Image.Image:
    """Extract the 1.8.9 center dot region [5..11, 5..11] (out of 16x16) onto a transparent canvas."""
    w, h = frame.size
    x1 = round(5 * w / 16)
    y1 = round(5 * h / 16)
    x2 = max(x1 + 1, round(11 * w / 16))
    y2 = max(y1 + 1, round(11 * h / 16))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(frame.crop((x1, y1, x2, y2)), (x1, y1))
    return canvas


def _crop_vertical_band_frame(frame: Image.Image) -> Image.Image:
    """Extract the central vertical strip [5..11, 0..16] from a cross texture when no line texture exists."""
    w, h = frame.size
    x1 = round(5 * w / 16)
    x2 = max(x1 + 1, round(11 * w / 16))
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    canvas.paste(frame.crop((x1, 0, x2, h)), (x1, 0))
    return canvas


def _copy_mcmeta_if_exists(src_png: Path, dst_png: Path) -> None:
    src_meta = src_png.with_name(src_png.name + ".mcmeta")
    if src_meta.is_file():
        dst_meta = dst_png.with_name(dst_png.name + ".mcmeta")
        if not dst_meta.exists():
            dst_meta.write_bytes(src_meta.read_bytes())


def convert_redstone_dust_1_9_forwards(pack_root: Path, block_dir_name: str = "block") -> int:
    """Convert <= 1.8.9 redstone_dust_cross/line (+ overlays) into 1.9+ dot/line0/line1/overlay."""
    bdir = pack_root / "assets" / "minecraft" / "textures" / block_dir_name
    if not bdir.is_dir():
        return 0

    cross_p = bdir / "redstone_dust_cross.png"
    line_p = bdir / "redstone_dust_line.png"
    cross_ov_p = bdir / "redstone_dust_cross_overlay.png"
    line_ov_p = bdir / "redstone_dust_line_overlay.png"

    if not any(p.is_file() for p in (cross_p, line_p, cross_ov_p, line_ov_p)):
        return 0

    dot_p = bdir / "redstone_dust_dot.png"
    line0_p = bdir / "redstone_dust_line0.png"
    line1_p = bdir / "redstone_dust_line1.png"
    ov_p = bdir / "redstone_dust_overlay.png"

    cross_im = _open_rgba(cross_p) if cross_p.is_file() else None
    line_im = _open_rgba(line_p) if line_p.is_file() else None
    cross_ov_im = _open_rgba(cross_ov_p) if cross_ov_p.is_file() else None
    line_ov_im = _open_rgba(line_ov_p) if line_ov_p.is_file() else None

    created = 0

    # 1. Line0 & Line1: 1.8 redstone_dust_line.png is horizontal -> rotate 90° CW to vertical for 1.9+
    vert_line_im: Image.Image | None = None
    line_meta_src: Path | None = None
    if line_im is not None:
        vert_line_im = _transform_square_frames(line_im, lambda fr: fr.transpose(Image.Transpose.ROTATE_270))
        line_meta_src = line_p
    elif cross_im is not None:
        vert_line_im = _transform_square_frames(cross_im, _crop_vertical_band_frame)
        line_meta_src = cross_p

    if vert_line_im is not None:
        for dst in (line0_p, line1_p):
            if not dst.exists():
                _save_png(vert_line_im, dst)
                if line_meta_src is not None:
                    _copy_mcmeta_if_exists(line_meta_src, dst)
                created += 1

    # 2. Dot: crop center [5..11, 5..11] of 1.8 redstone_dust_cross.png (NOT full cross!)
    if not dot_p.exists():
        if cross_im is not None:
            dot_im = _transform_square_frames(cross_im, _crop_center_dot_frame)
            _save_png(dot_im, dot_p)
            _copy_mcmeta_if_exists(cross_p, dot_p)
            created += 1
        elif line_im is not None:
            dot_im = _transform_square_frames(line_im, _crop_center_dot_frame)
            _save_png(dot_im, dot_p)
            _copy_mcmeta_if_exists(line_p, dot_p)
            created += 1

    # 3. Overlay: ALWAYS write redstone_dust_overlay.png if either legacy overlay exists
    #    (even when fully transparent, so vanilla's white sparkle overlay won't bleed through!)
    if not ov_p.exists() and (cross_ov_im is not None or line_ov_im is not None):
        ref_im = line_ov_im or cross_ov_im
        assert ref_im is not None
        ov_out = Image.new("RGBA", ref_im.size, (0, 0, 0, 0))
        if line_ov_im is not None and not _is_fully_transparent(line_ov_im):
            rot_ov = _transform_square_frames(line_ov_im, lambda fr: fr.transpose(Image.Transpose.ROTATE_270))
            if rot_ov.size != ov_out.size:
                rot_ov = rot_ov.resize(ov_out.size, Image.Resampling.NEAREST)
            ov_out = Image.alpha_composite(ov_out, rot_ov)
        if cross_ov_im is not None and not _is_fully_transparent(cross_ov_im):
            dot_ov = _transform_square_frames(cross_ov_im, _crop_center_dot_frame)
            if dot_ov.size != ov_out.size:
                dot_ov = dot_ov.resize(ov_out.size, Image.Resampling.NEAREST)
            ov_out = Image.alpha_composite(ov_out, dot_ov)
        _save_png(ov_out, ov_p)
        created += 1

    # 4. Remove obsolete 1.8 redstone dust files once migrated
    if created > 0:
        for old_p in (cross_p, line_p, cross_ov_p, line_ov_p):
            if old_p.is_file():
                old_p.unlink(missing_ok=True)
                old_m = old_p.with_name(old_p.name + ".mcmeta")
                if old_m.exists():
                    old_m.unlink(missing_ok=True)

    return created


def convert_redstone_dust_1_9_backwards(pack_root: Path, block_dir_name: str = "blocks") -> int:
    """Convert >= 1.9 redstone_dust_dot/line0/line1/overlay back to <= 1.8.9 cross/line (+ overlays)."""
    bdir = pack_root / "assets" / "minecraft" / "textures" / block_dir_name
    if not bdir.is_dir():
        return 0

    dot_p = bdir / "redstone_dust_dot.png"
    line0_p = bdir / "redstone_dust_line0.png"
    line1_p = bdir / "redstone_dust_line1.png"
    ov_p = bdir / "redstone_dust_overlay.png"

    if not any(p.is_file() for p in (dot_p, line0_p, line1_p, ov_p)):
        return 0

    cross_p = bdir / "redstone_dust_cross.png"
    line_p = bdir / "redstone_dust_line.png"
    cross_ov_p = bdir / "redstone_dust_cross_overlay.png"
    line_ov_p = bdir / "redstone_dust_line_overlay.png"

    dot_im = _open_rgba(dot_p) if dot_p.is_file() else None
    src_line_p = line0_p if line0_p.is_file() else (line1_p if line1_p.is_file() else None)
    line_im = _open_rgba(src_line_p) if src_line_p is not None else None
    ov_im = _open_rgba(ov_p) if ov_p.is_file() else None

    created = 0

    # 1. 1.8 line: rotate vertical line0 90° CCW back to horizontal
    horiz_line_im: Image.Image | None = None
    if line_im is not None:
        horiz_line_im = _transform_square_frames(line_im, lambda fr: fr.transpose(Image.Transpose.ROTATE_90))
        if not line_p.exists():
            _save_png(horiz_line_im, line_p)
            if src_line_p is not None:
                _copy_mcmeta_if_exists(src_line_p, line_p)
            created += 1

    # 2. 1.8 cross: composite vertical line + horizontal line + center dot
    if not cross_p.exists() and (line_im is not None or dot_im is not None):
        ref_im = line_im or dot_im
        assert ref_im is not None
        cross_out = Image.new("RGBA", ref_im.size, (0, 0, 0, 0))
        if line_im is not None:
            cross_out = Image.alpha_composite(cross_out, line_im)
        if horiz_line_im is not None:
            h_arm = horiz_line_im if horiz_line_im.size == cross_out.size else horiz_line_im.resize(cross_out.size, Image.Resampling.NEAREST)
            cross_out = Image.alpha_composite(cross_out, h_arm)
        if dot_im is not None:
            d_im = dot_im if dot_im.size == cross_out.size else dot_im.resize(cross_out.size, Image.Resampling.NEAREST)
            cross_out = Image.alpha_composite(cross_out, d_im)
        _save_png(cross_out, cross_p)
        created += 1

    # 3. 1.8 overlays
    if ov_im is not None:
        horiz_ov = _transform_square_frames(ov_im, lambda fr: fr.transpose(Image.Transpose.ROTATE_90))
        if not line_ov_p.exists():
            _save_png(horiz_ov, line_ov_p)
            created += 1
        if not cross_ov_p.exists():
            h_ov = horiz_ov if horiz_ov.size == ov_im.size else horiz_ov.resize(ov_im.size, Image.Resampling.NEAREST)
            cross_ov = Image.alpha_composite(ov_im, h_ov)
            _save_png(cross_ov, cross_ov_p)
            created += 1

    if created > 0:
        for old_p in (dot_p, line0_p, line1_p, ov_p):
            if old_p.is_file():
                old_p.unlink(missing_ok=True)
                old_m = old_p.with_name(old_p.name + ".mcmeta")
                if old_m.exists():
                    old_m.unlink(missing_ok=True)

    return created


# ---------------------------------------------------------------------------
# 1.12 <-> 1.13: Water grayscale/colorize & Map Icons layout
# ---------------------------------------------------------------------------

def grayscale_rgba(img: Image.Image) -> Image.Image:
    """Convert RGB to NTSC luminance grayscale while preserving exact alpha channel."""
    r, g, b, a = img.split()
    gray = img.convert("L")
    return Image.merge("RGBA", (gray, gray, gray, a))


def colorize_rgba(img: Image.Image, rgb: tuple[int, int, int]) -> Image.Image:
    """Multiply grayscale image by target RGB tint while preserving alpha."""
    gray = img.convert("L")
    a = img.getchannel("A")
    tr, tg, tb = rgb
    r = gray.point(lambda v: (v * tr) // 255)
    g = gray.point(lambda v: (v * tg) // 255)
    b = gray.point(lambda v: (v * tb) // 255)
    return Image.merge("RGBA", (r, g, b, a))


def convert_water_forwards_1_13(pack_root: Path) -> int:
    """Convert 1.12 blue water textures to 1.13+ grayscale biome-tinted water."""
    block_dir = pack_root / "assets" / "minecraft" / "textures" / "block"
    count = 0
    for name in ("water_still.png", "water_flow.png", "water_overlay.png"):
        p = block_dir / name
        if not p.is_file():
            continue
        im = _open_rgba(p)
        if im is None:
            continue
        _save_png(grayscale_rgba(im), p)
        count += 1
    return count


def convert_water_backwards_1_12(pack_root: Path) -> int:
    """Tint 1.13+ grayscale water textures blue for <= 1.12.2."""
    blocks_dir = pack_root / "assets" / "minecraft" / "textures" / "blocks"
    count = 0
    for name in ("water_still.png", "water_flow.png", "water_overlay.png"):
        p = blocks_dir / name
        if not p.is_file():
            continue
        im = _open_rgba(p)
        if im is None:
            continue
        _save_png(colorize_rgba(im, (45, 63, 244)), p)
        count += 1
    return count


_MAP_ICON_1_12_TO_1_13 = [
    ((0, 0), (0, 0)),
    ((8, 0), (8, 0)),
    ((16, 0), (16, 0)),
    ((24, 0), (24, 0)),
    ((0, 8), (32, 0)),
    ((8, 8), (40, 0)),
    ((16, 8), (48, 0)),
    ((24, 8), (56, 0)),
    ((0, 16), (64, 0)),
    ((8, 16), (72, 0)),
]


def convert_map_icons_1_13(pack_root: Path, forwards: bool = True) -> bool:
    """Remap map_icons.png between 1.12 (32x32) and 1.13-1.20.4 (128x128)."""
    p = pack_root / "assets" / "minecraft" / "textures" / "map" / "map_icons.png"
    if not p.is_file():
        return False
    src = _open_rgba(p)
    if src is None:
        return False
    w, h = src.size
    if forwards:
        # 32x32 -> 128x128 (scale 4x canvas)
        scale = max(1, w // 32)
        dst = Image.new("RGBA", (128 * scale, 128 * scale), (0, 0, 0, 0))
        for (sx, sy), (dx, dy) in _MAP_ICON_1_12_TO_1_13:
            _copy_rect(src, dst, 32, 32, 128, 128, sx, sy, sx + 8, sy + 8, dx, dy)
        _save_png(dst, p)
        return True
    else:
        scale = max(1, w // 128)
        dst = Image.new("RGBA", (32 * scale, 32 * scale), (0, 0, 0, 0))
        for (dx, dy), (sx, sy) in _MAP_ICON_1_12_TO_1_13:
            _copy_rect(src, dst, 128, 128, 32, 32, sx, sy, sx + 8, sy + 8, dx, dy)
        _save_png(dst, p)
        return True


# ---------------------------------------------------------------------------
# 1.14 <-> 1.15: Chest UV flip & Double Chest split/merge + Enchant Glint
# ---------------------------------------------------------------------------

def convert_chests_1_15_forwards(pack_root: Path) -> int:
    """Convert 1.14 chests to 1.15+ UV layout and split double chests into _left/_right."""
    chest_dir = pack_root / "assets" / "minecraft" / "textures" / "entity" / "chest"
    if not chest_dir.is_dir():
        return 0
    converted = 0

    # Double chests -> _left.png + _right.png
    for name in ("normal", "trapped", "christmas"):
        dbl_path = chest_dir / f"{name}_double.png"
        if not dbl_path.is_file():
            continue
        src = _open_rgba(dbl_path)
        if src is None:
            continue
        scale_w = max(1, src.width // 128)
        scale_h = max(1, src.height // 64)
        cw, ch = 64 * scale_w, 64 * scale_h

        left = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        for x1, y1, x2, y2, dx, dy, fl in [
            (59, 19, 74, 33, 14, 19, "v"),
            (59, 0, 74, 14, 14, 0, "v"),
            (29, 19, 44, 33, 29, 19, "v"),
            (29, 14, 44, 19, 43, 14, "180"),
            (29, 0, 44, 14, 29, 0, "v"),
            (44, 33, 58, 43, 29, 33, "180"),
            (29, 33, 44, 43, 43, 33, "180"),
            (58, 33, 73, 43, 14, 33, "180"),
            (44, 14, 58, 19, 29, 14, "180"),
            (58, 14, 73, 19, 14, 14, "180"),
            (4, 0, 5, 1, 1, 0, None),
            (2, 0, 3, 1, 2, 0, None),
            (2, 1, 5, 5, 1, 1, "180"),
        ]:
            _copy_rect(src, left, 128, 64, 64, 64, x1, y1, x2, y2, dx, dy, fl)
        _save_png(left, chest_dir / f"{name}_left.png")

        right = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        for x1, y1, x2, y2, dx, dy, fl in [
            (44, 0, 59, 14, 14, 0, "v"),
            (14, 0, 29, 14, 29, 0, "v"),
            (14, 19, 29, 33, 29, 19, "v"),
            (0, 14, 14, 19, 0, 14, "180"),
            (73, 14, 88, 19, 14, 14, "180"),
            (14, 14, 29, 19, 43, 14, "180"),
            (44, 19, 59, 33, 14, 19, "v"),
            (14, 33, 29, 43, 43, 33, "180"),
            (0, 33, 14, 43, 0, 33, "180"),
            (73, 33, 88, 43, 14, 33, "180"),
            (3, 0, 4, 1, 1, 0, None),
            (1, 0, 2, 1, 2, 0, None),
            (0, 1, 1, 5, 0, 1, "v"),
            (5, 1, 6, 5, 1, 1, "v"),
            (1, 1, 2, 5, 3, 1, "v"),
        ]:
            _copy_rect(src, right, 128, 64, 64, 64, x1, y1, x2, y2, dx, dy, fl)
        _save_png(right, chest_dir / f"{name}_right.png")
        dbl_path.unlink(missing_ok=True)
        converted += 1

    # Single chests
    for name in ("normal", "trapped", "christmas", "ender"):
        p = chest_dir / f"{name}.png"
        if not p.is_file():
            continue
        src = _open_rgba(p)
        if src is None:
            continue
        dst = Image.new("RGBA", src.size, (0, 0, 0, 0))
        for x1, y1, x2, y2, dx, dy, fl in [
            (14, 0, 28, 14, 28, 0, "v"),
            (28, 0, 42, 14, 14, 0, "v"),
            (28, 19, 42, 33, 14, 19, "v"),
            (14, 19, 28, 33, 28, 19, "v"),
            (28, 14, 42, 19, 28, 14, "180"),
            (42, 14, 56, 19, 14, 14, "180"),
            (14, 14, 28, 19, 42, 14, "180"),
            (0, 14, 14, 19, 0, 14, "180"),
            (0, 33, 14, 43, 0, 33, "180"),
            (42, 33, 56, 43, 14, 33, "180"),
            (28, 33, 42, 43, 28, 33, "180"),
            (14, 33, 28, 43, 42, 33, "180"),
            (0, 1, 1, 5, 0, 1, "v"),
            (3, 0, 5, 1, 1, 0, None),
            (1, 0, 3, 1, 3, 0, None),
            (1, 1, 3, 5, 4, 1, "180"),
            (3, 1, 6, 5, 1, 1, "180"),
        ]:
            _copy_rect(src, dst, 64, 64, 64, 64, x1, y1, x2, y2, dx, dy, fl)
        _save_png(dst, p)
        converted += 1

    return converted


def convert_chests_1_15_backwards(pack_root: Path) -> int:
    """Convert 1.15+ chests back to <= 1.14.4 UV layout and merge _left/_right into _double."""
    chest_dir = pack_root / "assets" / "minecraft" / "textures" / "entity" / "chest"
    if not chest_dir.is_dir():
        return 0
    converted = 0

    for name in ("normal", "trapped", "christmas"):
        left_p = chest_dir / f"{name}_left.png"
        right_p = chest_dir / f"{name}_right.png"
        if left_p.is_file() and right_p.is_file():
            lim = _open_rgba(left_p)
            rim = _open_rgba(right_p)
            if lim is not None and rim is not None:
                if rim.size != lim.size:
                    rim = rim.resize(lim.size, Image.Resampling.NEAREST)
                cw, ch = lim.size
                comb = Image.new("RGBA", (cw * 2, ch), (0, 0, 0, 0))
                comb.paste(lim, (0, 0))
                comb.paste(rim, (cw, 0))
                dst = Image.new("RGBA", (cw * 2, ch), (0, 0, 0, 0))
                for x1, y1, x2, y2, dx, dy, fl in [
                    (14, 19, 29, 33, 59, 19, "v"),
                    (14, 0, 29, 14, 59, 0, "v"),
                    (29, 19, 44, 33, 29, 19, "v"),
                    (43, 14, 58, 19, 29, 14, "180"),
                    (29, 0, 44, 14, 29, 0, "v"),
                    (29, 33, 43, 43, 44, 33, "180"),
                    (43, 33, 58, 43, 29, 33, "180"),
                    (14, 33, 29, 43, 58, 33, "180"),
                    (29, 14, 43, 19, 44, 14, "180"),
                    (14, 14, 29, 19, 58, 14, "180"),
                    (1, 0, 2, 1, 4, 0, None),
                    (2, 0, 3, 1, 2, 0, None),
                    (1, 1, 4, 5, 2, 1, "180"),
                    (78, 0, 93, 14, 44, 0, "v"),
                    (93, 0, 108, 14, 14, 0, "v"),
                    (93, 19, 108, 33, 14, 19, "v"),
                    (64, 14, 78, 19, 0, 14, "180"),
                    (78, 14, 93, 19, 73, 14, "180"),
                    (107, 14, 122, 19, 14, 14, "180"),
                    (78, 19, 93, 33, 44, 19, "v"),
                    (107, 33, 122, 43, 14, 33, "180"),
                    (64, 33, 78, 43, 0, 33, "180"),
                    (78, 33, 93, 43, 73, 33, "180"),
                    (65, 0, 66, 1, 3, 0, None),
                    (66, 0, 67, 1, 1, 0, None),
                    (64, 1, 65, 5, 0, 1, "v"),
                    (65, 1, 66, 5, 5, 1, "v"),
                    (67, 1, 68, 5, 1, 1, "v"),
                ]:
                    _copy_rect(comb, dst, 128, 64, 128, 64, x1, y1, x2, y2, dx, dy, fl)
                _save_png(dst, chest_dir / f"{name}_double.png")
                left_p.unlink(missing_ok=True)
                right_p.unlink(missing_ok=True)
                converted += 1

    for name in ("normal", "trapped", "christmas", "ender"):
        p = chest_dir / f"{name}.png"
        if not p.is_file():
            continue
        src = _open_rgba(p)
        if src is None:
            continue
        dst = Image.new("RGBA", src.size, (0, 0, 0, 0))
        for x1, y1, x2, y2, dx, dy, fl in [
            (28, 0, 42, 14, 14, 0, "v"),
            (14, 0, 28, 14, 28, 0, "v"),
            (14, 19, 28, 33, 28, 19, "v"),
            (28, 19, 42, 33, 14, 19, "v"),
            (28, 14, 42, 19, 28, 14, "180"),
            (42, 14, 56, 19, 14, 14, "180"),
            (14, 14, 28, 19, 42, 14, "180"),
            (0, 14, 14, 19, 0, 14, "180"),
            (0, 33, 14, 43, 0, 33, "180"),
            (42, 33, 56, 43, 14, 33, "180"),
            (28, 33, 42, 43, 28, 33, "180"),
            (14, 33, 28, 43, 42, 33, "180"),
            (0, 1, 1, 5, 0, 1, "v"),
            (1, 0, 3, 1, 3, 0, None),
            (3, 0, 5, 1, 1, 0, None),
            (4, 1, 6, 5, 1, 1, "180"),
            (1, 1, 4, 5, 3, 1, "180"),
        ]:
            _copy_rect(src, dst, 64, 64, 64, 64, x1, y1, x2, y2, dx, dy, fl)
        _save_png(dst, p)
        converted += 1

    return converted


def convert_enchant_glint_1_15(pack_root: Path, forwards: bool = True) -> bool:
    """Colorize 1.14 grayscale enchanted_item_glint to 1.15 purple (or reverse)."""
    p = pack_root / "assets" / "minecraft" / "textures" / "misc" / "enchanted_item_glint.png"
    if not p.is_file():
        return False
    im = _open_rgba(p)
    if im is None:
        return False
    out = colorize_rgba(im, (128, 64, 204)) if forwards else grayscale_rgba(im)
    _save_png(out, p)
    return True


# ---------------------------------------------------------------------------
# 1.18 Inventory compact effect, 1.19.3 Creative tabs, 1.19.4 Sliders, 1.20 Title
# ---------------------------------------------------------------------------

def patch_inventory_effect_1_18(pack_root: Path, forwards: bool = True) -> bool:
    p = pack_root / "assets" / "minecraft" / "textures" / "gui" / "container" / "inventory.png"
    if not p.is_file():
        return False
    src = _open_rgba(p)
    if src is None:
        return False
    dst = src.copy()
    if forwards:
        # Only fill compact effect box (0,198,32,32) if empty
        existing = _crop_scaled(src, [0, 198, 32, 32, 256, 256])
        if _is_fully_transparent(existing):
            _copy_rect(src, dst, 256, 256, 256, 256, 0, 166, 16, 198, 0, 198)
            _copy_rect(src, dst, 256, 256, 256, 256, 104, 166, 120, 198, 16, 198)
            _save_png(dst, p)
            return True
    else:
        _copy_rect(src, dst, 256, 256, 256, 256, 0, 198, 16, 230, 0, 166)
        _copy_rect(src, dst, 256, 256, 256, 256, 16, 198, 32, 230, 104, 166)
        _save_png(dst, p)
        return True
    return False


def convert_creative_tabs_1_19_3(pack_root: Path) -> bool:
    """Resize 1.19.2 28px creative inventory tabs to 1.19.3 26px tabs."""
    p = pack_root / "assets" / "minecraft" / "textures" / "gui" / "container" / "creative_inventory" / "tabs.png"
    if not p.is_file():
        return False
    src = _open_rgba(p)
    if src is None:
        return False
    dst = Image.new("RGBA", src.size, (0, 0, 0, 0))
    mapping = [(0, 0), (1, 1), (2, 2), (3, 3), (4, 4), (5, 4), (6, 5), (7, 6)]
    for new_idx, old_idx in mapping:
        ox = old_idx * 28
        nx = new_idx * 26
        _copy_rect(src, dst, 256, 256, 256, 256, ox, 0, ox + 14, 160, nx, 0)
        _copy_rect(src, dst, 256, 256, 256, 256, ox + 14, 0, ox + 28, 160, nx + 12, 0)
    # Preserve scrollers
    _copy_rect(src, dst, 256, 256, 256, 256, 232, 0, 256, 15, 232, 0)
    _save_png(dst, p)
    return True


def create_widget_sliders_1_19_4(pack_root: Path) -> bool:
    """Generate 1.19.4 gui/slider.png from widgets.png if slider.png doesn't exist."""
    gui_dir = pack_root / "assets" / "minecraft" / "textures" / "gui"
    widgets = gui_dir / "widgets.png"
    slider = gui_dir / "slider.png"
    if not widgets.is_file() or slider.is_file():
        return False
    src = _open_rgba(widgets)
    if src is None:
        return False
    dst = Image.new("RGBA", src.size, (0, 0, 0, 0))
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 46, 200, 66, 0, 0)
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 46, 200, 66, 0, 20)
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 66, 200, 86, 0, 40)
    _copy_rect(src, dst, 256, 256, 256, 256, 0, 86, 200, 106, 0, 60)
    _save_png(dst, slider)
    return True


def convert_title_logo_1_20(pack_root: Path) -> bool:
    """Convert 256x256 two-row Minecraft title logo into 1.20+ 274x64 single-line logo."""
    p = pack_root / "assets" / "minecraft" / "textures" / "gui" / "title" / "minecraft.png"
    if not p.is_file():
        return False
    src = _open_rgba(p)
    if src is None:
        return False
    w, h = src.size
    if w != h:  # Already converted wide logo
        return False
    scale = w / 256.0
    dst = Image.new("RGBA", (max(1, round(274 * scale)), max(1, round(64 * scale))), (0, 0, 0, 0))
    _copy_rect(src, dst, 256, 256, 274, 64, 0, 0, 156, 44, 0, 0)
    _copy_rect(src, dst, 256, 256, 274, 64, 0, 45, 119, 90, 155, 0)
    _save_png(dst, p)
    return True


def run_moon_phases_1_21_11(pack_root: Path, spec: dict[str, Any], forwards: bool = True) -> int:
    """Slice 1.21.11 moon_phases.png into 8 celestial/moon/*.png files (or stitch backwards)."""
    env_dir = pack_root / "assets" / "minecraft" / "textures" / "environment"
    if not env_dir.is_dir():
        return 0
    base_w, base_h = spec["width"], spec["height"]
    sheet_path = env_dir / spec["path"]
    textures = spec["textures"]

    if forwards:
        if not sheet_path.is_file():
            return 0
        src = _open_rgba(sheet_path)
        if src is None:
            return 0
        count = 0
        for t in textures:
            b = t["box"]
            out_img = _crop_scaled(src, [b["x"], b["y"], b["width"], b["height"], base_w, base_h])
            _save_png(out_img, env_dir / t["path"])
            count += 1
        sheet_path.unlink(missing_ok=True)
        meta = sheet_path.with_name(sheet_path.name + ".mcmeta")
        if meta.exists():
            meta.unlink(missing_ok=True)
        return count
    else:
        existing = [(env_dir / t["path"], t) for t in textures if (env_dir / t["path"]).is_file()]
        if not existing:
            return 0
        first_im = _open_rgba(existing[0][0])
        if first_im is None:
            return 0
        tile_w, tile_h = first_im.size
        canvas = Image.new("RGBA", (tile_w * 4, tile_h * 2), (0, 0, 0, 0))
        count = 0
        for p, t in existing:
            im = _open_rgba(p)
            if im is None:
                continue
            b = t["box"]
            dx = round(b["x"] * canvas.width / base_w)
            dy = round(b["y"] * canvas.height / base_h)
            if im.size != (tile_w, tile_h):
                im = im.resize((tile_w, tile_h), Image.Resampling.NEAREST)
            canvas.paste(im, (dx, dy))
            count += 1
        _save_png(canvas, sheet_path)
        for p, _ in existing:
            p.unlink(missing_ok=True)
            m = p.with_name(p.name + ".mcmeta")
            if m.exists():
                m.unlink(missing_ok=True)
        return count


def reverse_slicer_26_2(pack_root: Path, specs: list[dict[str, Any]]) -> int:
    """Best-effort reverse reconstruction of 26.2 block bed/sign textures back to entity/bed & entity/signs."""
    rebuilt = 0
    for entry in specs:
        in_rel = entry["input"]
        if entry.get("fallback_inputs"):
            continue  # Skip static bed helper
        outputs = entry.get("outputs", [])
        present = [o for o in outputs if (pack_root / o["output"]).is_file()]
        if not present:
            continue

        # Determine base size from first part or simple box
        first_out = present[0]
        if first_out.get("multipart"):
            base_w, base_h = first_out["base"]
            sample_im = _open_rgba(pack_root / first_out["output"])
            if sample_im is None:
                continue
            scale = max(1.0, sample_im.width / first_out["size"][0])
        else:
            bx, by, bw, bh, base_w, base_h = first_out["box"]
            sample_im = _open_rgba(pack_root / first_out["output"])
            if sample_im is None:
                continue
            scale = max(1.0, sample_im.width / bw)

        if abs(scale - round(scale)) < 0.05:
            scale = float(round(scale))
        cw, ch = max(1, round(base_w * scale)), max(1, round(base_h * scale))
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))

        inverse_op = {
            "mirror_v": "mirror_v",
            "mirror_h": "mirror_h",
            "rotate90": "rotate270",
            "rotate180": "rotate180",
            "rotate270": "rotate90",
        }

        for out_spec in present:
            im = _open_rgba(pack_root / out_spec["output"])
            if im is None:
                continue
            if out_spec.get("multipart"):
                ow, oh = out_spec["size"]
                for part in out_spec["parts"]:
                    bx, by, bw, bh, tw, th = part["box"]
                    ox, oy = part["offset"]
                    ops = part.get("ops", [])
                    # Dimensions of the rotated sub-image on the output canvas
                    rot_swaps = sum(1 for o in ops if o in ("rotate90", "rotate270")) % 2 == 1
                    pw, ph = (bh, bw) if rot_swaps else (bw, bh)
                    sub = _crop_scaled(im, [ox, oy, pw, ph, ow, oh])
                    for op in reversed(ops):
                        sub = _apply_op(sub, inverse_op.get(op, op) if isinstance(op, str) else op)
                    dx = round(bx * cw / tw)
                    dy = round(by * ch / th)
                    dw = max(1, round(bw * cw / tw))
                    dh = max(1, round(bh * ch / th))
                    if sub.size != (dw, dh):
                        sub = sub.resize((dw, dh), Image.Resampling.NEAREST)
                    canvas.paste(sub, (dx, dy))
            else:
                bx, by, bw, bh, tw, th = out_spec["box"]
                sub = im
                for op in reversed(out_spec.get("ops", [])):
                    sub = _apply_op(sub, inverse_op.get(op, op) if isinstance(op, str) else op)
                dx = round(bx * cw / tw)
                dy = round(by * ch / th)
                dw = max(1, round(bw * cw / tw))
                dh = max(1, round(bh * ch / th))
                if sub.size != (dw, dh):
                    sub = sub.resize((dw, dh), Image.Resampling.NEAREST)
                canvas.paste(sub, (dx, dy))

        _save_png(canvas, pack_root / in_rel)
        rebuilt += 1
    return rebuilt


# ---------------------------------------------------------------------------
# P1: OptiFine/MCPatcher anim/*.properties -> Native 1.20.2+ gui/sprites animations
# ---------------------------------------------------------------------------

def _sanitize_anim_segment(seg: str) -> str:
    s = seg.lower().replace(" ", "_").replace("(", "").replace(")", "")
    return re.sub(r"[^a-z0-9._\-]", "_", s)


def _normalize_anim_target(raw_to: str) -> str | None:
    """Normalize an OptiFine anim `to=` target into `assets/<ns>/textures/...` lowercase form."""
    val = raw_to.strip().replace("\\", "/")
    if not val:
        return None
    while val.startswith("./"):
        val = val[2:]
    val = val.lstrip("/")
    if ":" in val:
        ns, rest = val.split(":", 1)
        ns = ns.lower()
        rest = rest.lstrip("/")
        if not rest.startswith("textures/"):
            return None
        return f"assets/{ns}/{rest}".lower()
    low = val.lower()
    if low.startswith("assets/"):
        return low
    if low.startswith("textures/"):
        return f"assets/minecraft/{low}"
    return None


def _resolve_anim_from_file(pack_root: Path, prop_file: Path, raw_from: str) -> Path | None:
    """Locate the animation strip PNG referenced by `from=` (tolerating post-sanitization lowercase names)."""
    val = raw_from.strip().replace("\\", "/")
    if not val:
        return None
    if val.lower().startswith("minecraft:"):
        val = val[len("minecraft:"):]

    mc = pack_root / "assets" / "minecraft"
    bases: list[tuple[Path, str]] = []
    if val.startswith("./"):
        bases.append((prop_file.parent, val[2:]))
    elif val.startswith("~/"):
        rel = val[2:]
        bases.append((mc / "optifine", rel))
        bases.append((mc / "mcpatcher", rel))
    elif val.lower().startswith("assets/"):
        bases.append((pack_root, val))
    elif val.lower().startswith(("optifine/", "mcpatcher/")):
        sub = val.split("/", 1)[1]
        bases.append((mc / "optifine", sub))
        bases.append((mc / "mcpatcher", sub))
    elif val.lower().startswith("textures/"):
        bases.append((mc, val))
    else:
        bases.append((prop_file.parent, val))
        bases.append((mc, val))

    for base_dir, rel in bases:
        raw_parts = [p for p in rel.split("/") if p and p != "."]
        if not raw_parts or any(p == ".." for p in raw_parts):
            continue
        cand_raw = base_dir.joinpath(*raw_parts)
        if cand_raw.is_file():
            return cand_raw
        san_parts = [_sanitize_anim_segment(p) for p in raw_parts]
        cand_san = base_dir.joinpath(*san_parts)
        if cand_san.is_file():
            return cand_san
    return None


def _parse_int_safe(val: str | None, default: int | None = None) -> int | None:
    if val is None:
        return default
    try:
        return int(val.strip())
    except (TypeError, ValueError):
        return default


def _infer_anim_sheet_size(
    entry: dict[str, Any],
    ax: int,
    ay: int,
    aw: int,
    ah: int,
) -> tuple[int, int]:
    """Infer target sheet resolution (dst_w, dst_h) when the pack omitted the base static sheet."""
    outputs = [o for o in entry.get("outputs", []) if not o.get("multipart") and "box" in o]
    if not outputs:
        return (256, 256)
    base_tw, base_th = outputs[0]["box"][4], outputs[0]["box"][5]

    # Prefer an exact integer scale match against a known sprite box (handles 2x/4x HD standalone anims!)
    for out_spec in outputs:
        bx, by, bw, bh, tw, th = out_spec["box"]
        if tw != base_tw or th != base_th or bw <= 0 or bh <= 0:
            continue
        if aw % bw == 0 and ah % bh == 0:
            kx = aw // bw
            ky = ah // bh
            if kx == ky and kx >= 1 and ax == bx * kx and ay == by * ky:
                return (base_tw * kx, base_th * ky)

    for k in (1, 2, 4, 8, 16):
        if ax + aw <= base_tw * k and ay + ah <= base_th * k:
            return (base_tw * k, base_th * k)
    k = max(1, math.ceil(max((ax + aw) / max(1, base_tw), (ay + ah) / max(1, base_th))))
    return (base_tw * k, base_th * k)


def convert_optifine_anim_to_sprites_1_20_2(
    pack_root: Path,
    slicer_entries: list[dict[str, Any]],
    sheet_sizes: dict[str, tuple[int, int]],
    skip_empty_sprites: bool = True,
) -> dict[str, int]:
    """Convert OptiFine/MCPatcher anim/*.properties targeting 1.20.2 sliced HUD sheets into native
    vanilla gui/sprites/*.png + .png.mcmeta frame animations (no OptiFine/Animatica required!).
    """
    stats = {"props_converted": 0, "sprites_animated": 0}
    mc = pack_root / "assets" / "minecraft"
    anim_dirs = [d for d in (mc / "optifine" / "anim", mc / "mcpatcher" / "anim") if d.is_dir()]
    if not anim_dirs:
        return stats

    sheet_map: dict[str, dict[str, Any]] = {}
    for entry in slicer_entries:
        in_rel = entry.get("input")
        if isinstance(in_rel, str):
            sheet_map[in_rel.lower()] = entry

    prop_files: list[Path] = []
    for ad in anim_dirs:
        prop_files.extend(sorted(ad.rglob("*.properties")))

    for prop_file in prop_files:
        try:
            text = read_text_tolerant(prop_file)
        except OSError:
            continue

        props: dict[str, str] = {}
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith(("#", "!")) or "=" not in s:
                continue
            k, v = s.split("=", 1)
            props[k.strip()] = v.strip()

        to_rel = _normalize_anim_target(props.get("to", ""))
        if not to_rel or to_rel not in sheet_map:
            continue

        ax = _parse_int_safe(props.get("x"))
        ay = _parse_int_safe(props.get("y"))
        aw = _parse_int_safe(props.get("w"))
        ah = _parse_int_safe(props.get("h"))
        if ax is None or ay is None or aw is None or ah is None or aw <= 0 or ah <= 0:
            continue

        from_path = _resolve_anim_from_file(pack_root, prop_file, props.get("from", ""))
        if from_path is None:
            continue
        from_img = _open_rgba(from_path)
        if from_img is None or from_img.width <= 0 or from_img.height <= 0:
            continue

        # Normalize strip width to target animation width aw if needed
        if from_img.width != aw:
            scaled_h = max(ah, round(from_img.height * aw / from_img.width))
            from_img = from_img.resize((aw, scaled_h), Image.Resampling.NEAREST)

        num_frames = from_img.height // ah
        if num_frames < 1:
            continue

        entry = sheet_map[to_rel]
        dst_w, dst_h = sheet_sizes.get(to_rel) or _infer_anim_sheet_size(entry, ax, ay, aw, ah)

        default_dur = max(1, _parse_int_safe(props.get("duration"), 1) or 1)
        interp = props.get("interpolate", "").lower() == "true"

        # Parse optional tile.N & duration.N sequences
        tile_entries: list[tuple[int, int]] = []
        dur_overrides: dict[int, int] = {}
        for k, v in props.items():
            if k.startswith("tile."):
                idx = _parse_int_safe(k[5:])
                tv = _parse_int_safe(v)
                if idx is not None and tv is not None and 0 <= tv < num_frames:
                    tile_entries.append((idx, tv))
            elif k.startswith("duration."):
                idx = _parse_int_safe(k[9:])
                dv = _parse_int_safe(v)
                if idx is not None and dv is not None:
                    dur_overrides[idx] = max(1, dv)

        frames_spec: list[Any] | None = None
        if tile_entries:
            tile_entries.sort(key=lambda pair: pair[0])
            frames_spec = []
            for step_idx, tv in tile_entries:
                step_dur = dur_overrides.get(step_idx, default_dur)
                if step_dur != default_dur:
                    frames_spec.append({"index": tv, "time": step_dur})
                else:
                    frames_spec.append(tv)
        elif dur_overrides:
            frames_spec = []
            for fi in range(num_frames):
                step_dur = dur_overrides.get(fi, default_dur)
                if step_dur != default_dur:
                    frames_spec.append({"index": fi, "time": step_dur})
                else:
                    frames_spec.append(fi)

        converted_this_prop = 0
        for out_spec in entry.get("outputs", []):
            if out_spec.get("multipart") or "box" not in out_spec:
                continue
            bx, by, bw, bh, tw, th = out_spec["box"]
            sx1 = round(bx * dst_w / tw)
            sy1 = round(by * dst_h / th)
            sx2 = max(sx1 + 1, round((bx + bw) * dst_w / tw))
            sy2 = max(sy1 + 1, round((by + bh) * dst_h / th))
            sw, sh = sx2 - sx1, sy2 - sy1

            ix1 = max(ax, sx1)
            iy1 = max(ay, sy1)
            ix2 = min(ax + aw, sx2)
            iy2 = min(ay + ah, sy2)
            if ix2 <= ix1 or iy2 <= iy1:
                continue

            out_path = pack_root / out_spec["output"]
            if out_path.is_file():
                existing = _open_rgba(out_path)
                if existing is not None:
                    if existing.width == sw and existing.height > sh:
                        base_frame = existing.crop((0, 0, sw, sh))
                    elif existing.size != (sw, sh):
                        base_frame = existing.resize((sw, sh), Image.Resampling.NEAREST)
                    else:
                        base_frame = existing
                else:
                    base_frame = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
            else:
                base_frame = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))

            rel_dx = ix1 - sx1
            rel_dy = iy1 - sy1
            crop_x1 = ix1 - ax
            crop_y1 = iy1 - ay
            crop_x2 = ix2 - ax
            crop_y2 = iy2 - ay

            if num_frames == 1 and not (frames_spec and len(frames_spec) >= 2):
                frame = base_frame.copy()
                sub = from_img.crop((crop_x1, crop_y1, crop_x2, crop_y2))
                frame.paste(sub, (rel_dx, rel_dy))
                if skip_empty_sprites and _is_fully_transparent(frame):
                    continue
                _save_png(frame, out_path)
                converted_this_prop += 1
                continue

            strip = Image.new("RGBA", (sw, sh * num_frames), (0, 0, 0, 0))
            for fi in range(num_frames):
                anim_fr = from_img.crop((0, fi * ah, aw, (fi + 1) * ah))
                sub = anim_fr.crop((crop_x1, crop_y1, crop_x2, crop_y2))
                frame = base_frame.copy()
                # Exact glTexSubImage2D semantics: overwrite target sub-rectangle directly
                frame.paste(sub, (rel_dx, rel_dy))
                strip.paste(frame, (0, fi * sh))

            if skip_empty_sprites and _is_fully_transparent(strip):
                continue

            _save_png(strip, out_path)

            # Merge animation block into existing .png.mcmeta (preserving gui.scaling nine_slice!)
            meta_path = out_path.with_name(out_path.name + ".mcmeta")
            meta_data: dict[str, Any] = {}
            if meta_path.is_file():
                parsed, _, err = read_json_lenient(meta_path)
                if not err and isinstance(parsed, dict):
                    meta_data = parsed
            elif "metadata" in out_spec and isinstance(out_spec["metadata"], dict):
                meta_data = copy.deepcopy(out_spec["metadata"])

            anim_section: dict[str, Any] = {"frametime": default_dur}
            # Explicit pixel width/height REQUIRED for non-square GUI sprites (e.g. 182x22 hotbar, 200x20 button)
            if sw != sh:
                anim_section["width"] = sw
                anim_section["height"] = sh
            if interp:
                anim_section["interpolate"] = True
            if frames_spec:
                anim_section["frames"] = frames_spec

            meta_data["animation"] = anim_section
            write_json_strict(meta_path, meta_data)
            converted_this_prop += 1
            stats["sprites_animated"] += 1

        if converted_this_prop > 0:
            stats["props_converted"] += 1
            # Remove now-obsolete .properties targeting sheets deleted in 1.20.2+ (widgets.png / icons.png / etc.)
            if entry.get("delete_source"):
                prop_file.unlink(missing_ok=True)

    return stats
