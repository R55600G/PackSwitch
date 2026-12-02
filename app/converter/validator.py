"""Post-conversion Minecraft in-game readiness validator."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image

from .versions import VersionInfo

LEGAL_RL_RE = re.compile(r"^[a-z0-9/._\-]+$")


@dataclass
class ValidationReport:
    status: str  # "ready" | "ready_with_warnings" | "issues_found"
    json_checked: int = 0
    json_errors: list[str] = field(default_factory=list)
    png_checked: int = 0
    png_errors: list[str] = field(default_factory=list)
    path_warnings: list[str] = field(default_factory=list)
    mcmeta_ok: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "json_checked": self.json_checked,
            "json_errors": self.json_errors[:25],
            "png_checked": self.png_checked,
            "png_errors": self.png_errors[:25],
            "path_warnings": self.path_warnings[:25],
            "mcmeta_ok": self.mcmeta_ok,
            "warnings": self.warnings[:25],
        }


def validate_pack(pack_root: Path, target: VersionInfo) -> ValidationReport:
    """Validate that a converted pack will load cleanly in the target Minecraft version."""
    report = ValidationReport(status="ready")

    # 1. Verify pack.mcmeta
    mcmeta_path = pack_root / "pack.mcmeta"
    if not mcmeta_path.is_file():
        report.warnings.append("缺少 pack.mcmeta 文件")
        report.mcmeta_ok = False
    else:
        try:
            raw = mcmeta_path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):
                report.warnings.append("pack.mcmeta 仍包含 UTF-8 BOM")
            data = json.loads(raw.decode("utf-8"))
            pack_sec = data.get("pack", {})
            if target.uses_min_max_format:
                if "min_format" in pack_sec and "max_format" in pack_sec:
                    report.mcmeta_ok = True
                else:
                    report.warnings.append(f"目标版本 {target.id} 需要 min_format 与 max_format 字段")
            else:
                if pack_sec.get("pack_format") == target.pack_format:
                    report.mcmeta_ok = True
                else:
                    report.warnings.append(
                        f"pack_format ({pack_sec.get('pack_format')}) 与目标版本 {target.id} ({target.pack_format}) 不匹配"
                    )
        except Exception as exc:
            report.json_errors.append(f"pack.mcmeta: {exc}")

    # 2. Verify every .json and .mcmeta under pack_root is strictly valid JSON (crucial for 1.21.6+)
    for p in pack_root.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(pack_root).as_posix()
        low = p.name.lower()

        if low.endswith(".json") or low.endswith(".mcmeta"):
            report.json_checked += 1
            try:
                json.loads(p.read_text(encoding="utf-8"))
            except Exception as exc:
                report.json_errors.append(f"{rel}: {exc}")

        elif low.endswith(".png"):
            report.png_checked += 1
            try:
                if p.stat().st_size == 0:
                    report.png_errors.append(f"{rel}: 空文件 (0 字节)")
                else:
                    with Image.open(p) as im:
                        im.verify()
            except Exception as exc:
                report.png_errors.append(f"{rel}: {exc}")

        # 3. ResourceLocation path legality check for MC >= 1.11
        if target.order >= 142 and rel.startswith("assets/"):
            parts = rel.split("/")
            if len(parts) >= 3:
                ns = parts[1]
                sub = "/".join(parts[2:])
                if not LEGAL_RL_RE.match(ns) or not LEGAL_RL_RE.match(sub):
                    report.path_warnings.append(rel)

    if report.json_errors or report.png_errors or not report.mcmeta_ok:
        report.status = "issues_found"
    elif report.warnings or report.path_warnings:
        report.status = "ready_with_warnings"
    else:
        report.status = "ready"

    return report
