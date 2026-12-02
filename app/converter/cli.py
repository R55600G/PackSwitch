"""Command-line interface for PackSwitch Minecraft Resource Pack Converter (1.7 - 26.4)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from ..env_isolation import OUTPUT_DIR, setup_isolation
from .detector import inspect_pack
from .pipeline import ConversionOptions, convert_pack
from .versions import get_all_versions


def main(argv: list[str] | None = None) -> int:
    setup_isolation()
    parser = argparse.ArgumentParser(
        prog="packswitch",
        description="Minecraft Java Edition Resource Pack Converter (1.7.2 – 26.4)",
    )
    sub = parser.add_subparsers(dest="cmd")

    p_list = sub.add_parser("versions", help="List all supported Minecraft versions")
    p_list.add_argument("--json", action="store_true", dest="as_json")

    p_insp = sub.add_parser("inspect", help="Inspect a resource pack (.zip or folder)")
    p_insp.add_argument("source", type=Path)

    p_conv = sub.add_parser("convert", help="Convert a resource pack to target Minecraft version")
    p_conv.add_argument("source", type=Path, help="Input .zip or resource pack folder")
    p_conv.add_argument("-f", "--from", dest="from_version", default="auto", help="Source version or 'auto'")
    p_conv.add_argument("-t", "--to", dest="to_version", required=True, help="Target version (e.g. 1.8.9, 1.20.1, 1.21.4, 26.3)")
    p_conv.add_argument("-o", "--output", type=Path, default=None, help="Output .zip or folder path")
    p_conv.add_argument("--folder", action="store_true", help="Output as unpacked folder instead of .zip")
    p_conv.add_argument("--shaders", choices=["auto", "keep", "remove"], default="auto")
    p_conv.add_argument("--gui-light", choices=["none", "front", "side"], default="none")

    args = parser.parse_args(argv)

    if args.cmd == "versions":
        vers = [v.to_dict() for v in get_all_versions()]
        if args.as_json:
            print(json.dumps(vers, ensure_ascii=False, indent=2))
        else:
            for v in reversed(vers):
                print(f"{v['id']:12s}  format={v['format_label']:5s}  {v['group']}")
        return 0

    if args.cmd == "inspect":
        info = inspect_pack(args.source)
        print(json.dumps(info.to_dict(), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "convert":
        out = args.output
        if out is None:
            stem = args.source.stem if args.source.is_file() else args.source.name
            out = OUTPUT_DIR / f"{stem}_MC{args.to_version}{'' if args.folder else '.zip'}"
        opts = ConversionOptions(
            from_version=args.from_version,
            to_version=args.to_version,
            output_as_folder=args.folder,
            shader_policy=args.shaders,
            gui_light=args.gui_light,
        )
        res = convert_pack(
            args.source,
            out,
            opts,
            progress_cb=lambda i, n, name, detail: print(f"[{i:02d}/{n:02d}] {name}: {detail}"),
        )
        if res.success:
            print(f"\nDONE -> {res.output_path} ({res.elapsed_ms} ms)")
            return 0
        print(f"\nFAILED: {res.error}", file=sys.stderr)
        return 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
