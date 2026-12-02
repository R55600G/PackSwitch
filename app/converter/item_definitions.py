"""Complete Minecraft 1.21.4+ Item Model Definitions (assets/<ns>/items/*.json) converter.

Migrates legacy models/item/*.json 'overrides' (custom_model_data, damage, bow pulling/pull,
crossbow charged/firework/pull, fishing_rod cast, shield blocking, elytra broken,
compass angle, clock time, trident throwing, bundle filled, goat_horn tooting, brush brushing)
to 1.21.4 – 26.4 data-driven item model definitions, and supports reverse downgrade back to <=1.21.3.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .io_utils import read_json_lenient, write_json_strict


def _safe_float(val: Any) -> float | None:
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _ensure_ns(model_ref: str, default_ns: str = "minecraft") -> str:
    if ":" in model_ref:
        return model_ref
    return f"{default_ns}:{model_ref}"


def _model_leaf(model_ref: str, default_ns: str = "minecraft") -> dict[str, Any]:
    return {"type": "minecraft:model", "model": _ensure_ns(model_ref, default_ns)}


def _build_override_tree(
    base_model_id: str,
    overrides: list[dict[str, Any]],
    item_name: str,
    namespace: str = "minecraft",
) -> dict[str, Any]:
    """Build a valid 1.21.4+ item model dispatch tree from legacy overrides list."""
    clean = [
        o for o in overrides
        if isinstance(o, dict) and isinstance(o.get("predicate"), dict) and isinstance(o.get("model"), str)
    ]
    base_leaf = _model_leaf(base_model_id, namespace)
    if not clean:
        return base_leaf

    # Collect all predicate keys used across overrides
    all_keys: set[str] = set()
    for o in clean:
        all_keys.update(o["predicate"].keys())

    # 1. Mixed or pure custom_model_data (group by CMD threshold first if present)
    if "custom_model_data" in all_keys:
        by_cmd: dict[float, list[dict[str, Any]]] = {}
        without_cmd: list[dict[str, Any]] = []
        for o in clean:
            pred = dict(o["predicate"])
            if "custom_model_data" in pred:
                val = _safe_float(pred.pop("custom_model_data"))
                if val is not None:
                    by_cmd.setdefault(val, []).append({"predicate": pred, "model": o["model"]})
                else:
                    without_cmd.append(o)
            else:
                without_cmd.append(o)

        fallback_node = (
            _build_override_tree(base_model_id, without_cmd, item_name, namespace)
            if without_cmd
            else base_leaf
        )
        entries = []
        for cmd_val in sorted(by_cmd.keys()):
            sub_list = by_cmd[cmd_val]
            # Find the base entry for this CMD (one with empty remaining predicate)
            base_sub = next((x["model"] for x in sub_list if not x["predicate"]), sub_list[0]["model"])
            extra_sub = [x for x in sub_list if x["predicate"]]
            sub_tree = (
                _build_override_tree(base_sub, extra_sub, item_name, namespace)
                if extra_sub
                else _model_leaf(base_sub, namespace)
            )
            entries.append({
                "threshold": int(cmd_val) if cmd_val.is_integer() else cmd_val,
                "model": sub_tree,
            })
        return {
            "type": "minecraft:range_dispatch",
            "property": "minecraft:custom_model_data",
            "entries": entries,
            "fallback": fallback_node,
        }

    # 2. Crossbow (charged / firework / pulling / pull)
    if "charged" in all_keys or "firework" in all_keys:
        firework_model = None
        arrow_model = None
        pull_entries: list[tuple[float, str]] = []
        pull_base = None
        for o in clean:
            p = o["predicate"]
            if p.get("firework"):
                firework_model = o["model"]
            elif p.get("charged"):
                arrow_model = o["model"]
            elif p.get("pulling"):
                if "pull" in p:
                    pv = _safe_float(p["pull"])
                    if pv is not None:
                        pull_entries.append((pv, o["model"]))
                else:
                    pull_base = o["model"]

        pull_node: dict[str, Any] = _model_leaf(pull_base or base_model_id, namespace)
        if pull_entries:
            pull_entries.sort(key=lambda x: x[0])
            pull_node = {
                "type": "minecraft:range_dispatch",
                "property": "minecraft:crossbow/pull",
                "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in pull_entries],
                "fallback": pull_node,
            }

        not_charged: dict[str, Any] = {
            "type": "minecraft:condition",
            "property": "minecraft:using_item",
            "on_true": pull_node,
            "on_false": base_leaf,
        }

        cases = []
        if arrow_model:
            cases.append({"when": "arrow", "model": _model_leaf(arrow_model, namespace)})
        if firework_model:
            cases.append({"when": "rocket", "model": _model_leaf(firework_model, namespace)})
        if cases:
            return {
                "type": "minecraft:select",
                "property": "minecraft:charge_type",
                "cases": cases,
                "fallback": not_charged,
            }
        return not_charged

    # 3. Bow (pulling + pull)
    if "pulling" in all_keys or "pull" in all_keys:
        pull_base = None
        pull_entries = []
        for o in clean:
            p = o["predicate"]
            if "pull" in p:
                pv = _safe_float(p["pull"])
                if pv is not None:
                    pull_entries.append((pv, o["model"]))
            elif p.get("pulling"):
                pull_base = o["model"]
        pull_entries.sort(key=lambda x: x[0])
        on_true: dict[str, Any]
        if pull_entries:
            on_true = {
                "type": "minecraft:range_dispatch",
                "property": "minecraft:use_duration",
                "scale": 0.05,
                "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in pull_entries],
                "fallback": _model_leaf(pull_base or base_model_id, namespace),
            }
        else:
            on_true = _model_leaf(pull_base or base_model_id, namespace)
        return {
            "type": "minecraft:condition",
            "property": "minecraft:using_item",
            "on_true": on_true,
            "on_false": base_leaf,
        }

    # 4. Damage / durability
    if "damage" in all_keys:
        dmg_entries = []
        for o in clean:
            if "damage" in o["predicate"]:
                dv = _safe_float(o["predicate"]["damage"])
                if dv is not None:
                    dmg_entries.append((dv, o["model"]))
        dmg_entries.sort(key=lambda x: x[0])
        return {
            "type": "minecraft:range_dispatch",
            "property": "minecraft:damage",
            "normalize": True,
            "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in dmg_entries],
            "fallback": base_leaf,
        }

    # 5. Compass (angle)
    if "angle" in all_keys:
        angle_entries = sorted(
            [(v, o["model"]) for o in clean if "angle" in o["predicate"] and (v := _safe_float(o["predicate"]["angle"])) is not None],
            key=lambda x: x[0],
        )
        return {
            "type": "minecraft:range_dispatch",
            "property": "minecraft:compass",
            "target": "recovery" if "recovery" in item_name else "spawn",
            "scale": 1.0,
            "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in angle_entries],
            "fallback": base_leaf,
        }

    # 6. Clock (time)
    if "time" in all_keys:
        time_entries = sorted(
            [(v, o["model"]) for o in clean if "time" in o["predicate"] and (v := _safe_float(o["predicate"]["time"])) is not None],
            key=lambda x: x[0],
        )
        return {
            "type": "minecraft:range_dispatch",
            "property": "minecraft:time",
            "source": "daytime",
            "scale": 1.0,
            "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in time_entries],
            "fallback": base_leaf,
        }

    # 7. Bundle (filled)
    if "filled" in all_keys:
        fill_entries = sorted(
            [(v, o["model"]) for o in clean if "filled" in o["predicate"] and (v := _safe_float(o["predicate"]["filled"])) is not None],
            key=lambda x: x[0],
        )
        return {
            "type": "minecraft:range_dispatch",
            "property": "minecraft:bundle/fullness",
            "entries": [{"threshold": t, "model": _model_leaf(m, namespace)} for t, m in fill_entries],
            "fallback": base_leaf,
        }

    # 8. Simple boolean conditions
    bool_map = {
        "cast": "minecraft:fishing_rod/cast",
        "broken": "minecraft:broken",
        "blocking": "minecraft:using_item",
        "throwing": "minecraft:using_item",
        "tooting": "minecraft:using_item",
        "brushing": "minecraft:using_item",
        "damaged": "minecraft:damaged",
    }
    for key, prop in bool_map.items():
        if key in all_keys:
            match = next((o["model"] for o in clean if o["predicate"].get(key)), None)
            if match:
                return {
                    "type": "minecraft:condition",
                    "property": prop,
                    "on_true": _model_leaf(match, namespace),
                    "on_false": base_leaf,
                }

    return base_leaf


def migrate_overrides_to_items_1_21_4(pack_root: Path) -> dict[str, int]:
    """Scan all namespaces' models/item/*.json and generate 1.21.4+ assets/<ns>/items/<name>.json."""
    stats = {"items_created": 0, "overrides_cleaned": 0}
    assets_dir = pack_root / "assets"
    if not assets_dir.is_dir():
        return stats

    for ns_dir in assets_dir.iterdir():
        if not ns_dir.is_dir():
            continue
        ns = ns_dir.name
        item_models_dir = ns_dir / "models" / "item"
        if not item_models_dir.is_dir():
            continue

        items_out_dir = ns_dir / "items"
        for model_file in item_models_dir.rglob("*.json"):
            data, _, err = read_json_lenient(model_file)
            if err or not isinstance(data, dict):
                continue
            overrides = data.get("overrides")
            if not isinstance(overrides, list) or not overrides:
                continue

            rel_stem = model_file.relative_to(item_models_dir).with_suffix("").as_posix()
            base_model_id = f"{ns}:item/{rel_stem}"
            item_def_path = items_out_dir / f"{rel_stem}.json"

            # Only generate items/<name>.json if not already explicitly provided by the pack
            if not item_def_path.exists():
                tree = _build_override_tree(base_model_id, overrides, rel_stem, ns)
                write_json_strict(item_def_path, {"model": tree})
                stats["items_created"] += 1

            # Remove obsolete 'overrides' field from models/item/*.json
            data.pop("overrides", None)
            write_json_strict(model_file, data)
            stats["overrides_cleaned"] += 1

    return stats


def _extract_overrides_from_tree(
    node: dict[str, Any],
    inherited_pred: dict[str, Any] | None = None,
    item_name: str = "",
) -> list[dict[str, Any]]:
    """Reverse-convert a 1.21.4+ item model definition tree into legacy overrides."""
    if not isinstance(node, dict):
        return []
    pred = dict(inherited_pred or {})
    t = node.get("type", "").removeprefix("minecraft:")
    out: list[dict[str, Any]] = []

    if t == "model":
        if pred and isinstance(node.get("model"), str):
            out.append({"predicate": pred, "model": node["model"]})
        return out

    if t == "range_dispatch":
        prop = node.get("property", "").removeprefix("minecraft:")
        prop_map = {
            "custom_model_data": "custom_model_data",
            "damage": "damage",
            "use_duration": "pull",
            "crossbow/pull": "pull",
            "compass": "angle",
            "time": "time",
            "bundle/fullness": "filled",
        }
        legacy_key = prop_map.get(prop)
        if "fallback" in node:
            out.extend(_extract_overrides_from_tree(node["fallback"], pred, item_name))
        if legacy_key:
            for entry in node.get("entries", []):
                if not isinstance(entry, dict) or "threshold" not in entry or "model" not in entry:
                    continue
                sub_pred = dict(pred)
                sub_pred[legacy_key] = entry["threshold"]
                out.extend(_extract_overrides_from_tree(entry["model"], sub_pred, item_name))
        return out

    if t == "condition":
        prop = node.get("property", "").removeprefix("minecraft:")
        using_key_by_item = {
            "shield": "blocking",
            "trident": "throwing",
            "goat_horn": "tooting",
            "brush": "brushing",
        }
        cond_map = {
            "fishing_rod/cast": "cast",
            "broken": "broken",
            "using_item": using_key_by_item.get(item_name.lower(), "pulling"),
            "damaged": "damaged",
        }
        legacy_key = cond_map.get(prop)
        if "on_false" in node:
            out.extend(_extract_overrides_from_tree(node["on_false"], pred, item_name))
        if legacy_key and "on_true" in node:
            sub_pred = dict(pred)
            sub_pred[legacy_key] = 1
            out.extend(_extract_overrides_from_tree(node["on_true"], sub_pred, item_name))
        return out

    if t == "select":
        prop = node.get("property", "").removeprefix("minecraft:")
        if "fallback" in node:
            out.extend(_extract_overrides_from_tree(node["fallback"], pred, item_name))
        if prop == "charge_type":
            for case in node.get("cases", []):
                if not isinstance(case, dict) or "model" not in case:
                    continue
                sub_pred = dict(pred)
                sub_pred["charged"] = 1
                if case.get("when") == "rocket":
                    sub_pred["firework"] = 1
                out.extend(_extract_overrides_from_tree(case["model"], sub_pred, item_name))
        return out

    return out


def downgrade_items_to_overrides_pre_1_21_4(pack_root: Path) -> dict[str, int]:
    """Convert 1.21.4+ assets/<ns>/items/*.json back into models/item/*.json overrides for <=1.21.3."""
    import shutil

    stats = {"models_updated": 0, "items_removed": 0}
    assets_dir = pack_root / "assets"
    if not assets_dir.is_dir():
        return stats

    for ns_dir in assets_dir.iterdir():
        if not ns_dir.is_dir():
            continue
        items_dir = ns_dir / "items"
        if not items_dir.is_dir():
            continue
        item_models_dir = ns_dir / "models" / "item"

        for item_file in items_dir.rglob("*.json"):
            data, _, err = read_json_lenient(item_file)
            if err or not isinstance(data, dict) or not isinstance(data.get("model"), dict):
                continue
            rel = item_file.relative_to(items_dir)
            overrides = _extract_overrides_from_tree(data["model"], item_name=rel.stem)
            if overrides:
                model_path = item_models_dir / rel
                if model_path.is_file():
                    mdata, _, merr = read_json_lenient(model_path)
                    if not merr and isinstance(mdata, dict):
                        mdata["overrides"] = overrides
                        write_json_strict(model_path, mdata)
                        stats["models_updated"] += 1
            stats["items_removed"] += 1

        shutil.rmtree(items_dir, ignore_errors=True)

    return stats
