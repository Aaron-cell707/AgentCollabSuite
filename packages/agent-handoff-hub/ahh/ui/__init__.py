"""Tkinter front end for AHH.

The UI is deliberately thin: it reads ``Store``, calls ``brief`` / ``export`` and
renders what those return. It never re-derives a digest, rewrites a handoff or
talks to a host, so everything below can be tested without a window.
"""

from __future__ import annotations

__all__ = ["app", "model", "recent"]
