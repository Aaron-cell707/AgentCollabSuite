"""``python -m ahh.ui`` — same window as ``ahh_ui.cmd``."""

from __future__ import annotations

from .app import main

if __name__ == "__main__":
    raise SystemExit(main())
