"""Top-level entry script for PyInstaller portable builds and direct execution."""

from __future__ import annotations

import multiprocessing
import sys


def _bootstrap() -> None:
    multiprocessing.freeze_support()
    from app.main import main

    main()


if __name__ == "__main__":
    _bootstrap()
