"""Complete Minecraft Java Edition resource pack version registry (1.7.2 – 26.4)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from ..env_isolation import CONVERTER_DATA_DIR as DATA_DIR
except Exception:
    DATA_DIR = Path(__file__).resolve().parent / "data"


@dataclass(frozen=True)
class VersionInfo:
    id: str
    group: str
    order: int
    pack_format: int
    minor: int
    era: str
    year_ver: bool
    release_date: str = ""
    is_snapshot: bool = False

    @property
    def format_label(self) -> str:
        if self.pack_format >= 65:
            return f"{self.pack_format}.{self.minor}"
        return str(self.pack_format)

    @property
    def uses_min_max_format(self) -> bool:
        """1.21.9+ (resource pack format >= 65) uses min_format / max_format."""
        return self.order >= 250 or self.pack_format >= 65

    @property
    def uses_supported_formats(self) -> bool:
        """1.20.2 – 1.21.8 supports supported_formats alongside pack_format."""
        return 232 <= self.order < 250

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "group": self.group,
            "order": self.order,
            "pack_format": self.pack_format,
            "minor": self.minor,
            "format_label": self.format_label,
            "era": self.era,
            "year_ver": self.year_ver,
            "release_date": self.release_date,
            "is_snapshot": self.is_snapshot,
        }


@lru_cache(maxsize=1)
def _load_raw() -> dict[str, Any]:
    return json.loads((DATA_DIR / "versions.json").read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def get_all_versions() -> tuple[VersionInfo, ...]:
    raw = _load_raw()["versions"]
    return tuple(
        VersionInfo(
            id=v["id"],
            group=v["group"],
            order=int(v["order"]),
            pack_format=int(v["pack_format"]),
            minor=int(v.get("minor", 0)),
            era=v["era"],
            year_ver=bool(v.get("year_ver", False)),
            release_date=v.get("release_date", ""),
            is_snapshot=bool(v.get("is_snapshot", False)),
        )
        for v in raw
    )


@lru_cache(maxsize=1)
def _version_lookup() -> dict[str, VersionInfo]:
    by_id = {v.id: v for v in get_all_versions()}
    aliases = _load_raw().get("aliases", {})
    lookup = dict(by_id)
    for alias, target in aliases.items():
        if target in by_id:
            lookup[alias] = by_id[target]
    return lookup


def resolve_version(version_str: str) -> VersionInfo:
    """Resolve a Minecraft version string (e.g. '1.8.9', '1.20', '26.3', 'latest') to VersionInfo."""
    key = version_str.strip().lower()
    lookup = _version_lookup()
    if key in lookup:
        return lookup[key]
    # Try stripping trailing .0
    if key.endswith(".0") and key[:-2] in lookup:
        return lookup[key[:-2]]
    raise ValueError(f"Unsupported Minecraft version: {version_str!r}")


def guess_version_by_pack_format(pack_format: int | float | str | list[int] | None) -> VersionInfo | None:
    """Return the canonical VersionInfo matching a declared pack_format number."""
    if pack_format is None:
        return None
    major: int
    minor: int = 0
    try:
        if isinstance(pack_format, list) and len(pack_format) >= 1:
            major = int(pack_format[0])
            minor = int(pack_format[1]) if len(pack_format) > 1 else 0
        elif isinstance(pack_format, float):
            major = int(pack_format)
            minor = int(round((pack_format - major) * 10))
        elif isinstance(pack_format, (int, str)):
            s = str(pack_format).strip()
            if "." in s:
                a, b = s.split(".", 1)
                major, minor = int(a), int(b)
            else:
                major = int(s)
        else:
            return None
    except (TypeError, ValueError):
        return None

    versions = get_all_versions()
    # Exact major+minor matches (prefer highest release version in that format bucket)
    exact = [v for v in versions if v.pack_format == major and v.minor == minor]
    if exact:
        return exact[-1]
    same_major = [v for v in versions if v.pack_format == major]
    if same_major:
        return same_major[-1]
    # Nearest lower format bucket (for snapshot formats between releases)
    lower = [v for v in versions if v.pack_format <= major]
    if lower:
        return lower[-1]
    return versions[-1]


def build_pack_mcmeta_pack_section(
    target: VersionInfo,
    existing_pack: dict[str, Any] | None = None,
    description_override: str | None = None,
) -> dict[str, Any]:
    """Generate a 100% Mojang-compliant 'pack' section for pack.mcmeta for any version 1.7 - 26.4."""
    pack_obj = dict(existing_pack or {})
    if description_override is not None:
        pack_obj["description"] = description_override
    elif "description" not in pack_obj:
        pack_obj["description"] = f"Converted for Minecraft {target.id}"

    # Remove stale format keys before writing clean target-appropriate keys
    for key in ("pack_format", "supported_formats", "min_format", "max_format"):
        pack_obj.pop(key, None)

    if target.uses_min_max_format:
        # 1.21.9+ (format >= 65): min_format + max_format only; NO legacy pack_format or supported_formats
        pack_obj["min_format"] = [target.pack_format, target.minor]
        pack_obj["max_format"] = target.pack_format
    elif target.uses_supported_formats:
        # 1.20.2 - 1.21.8
        pack_obj["pack_format"] = target.pack_format
        pack_obj["supported_formats"] = [target.pack_format, target.pack_format]
    else:
        # 1.7.2 - 1.20.1
        pack_obj["pack_format"] = target.pack_format

    return pack_obj
