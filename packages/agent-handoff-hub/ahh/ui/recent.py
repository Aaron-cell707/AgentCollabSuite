"""最近打开的项目：一个很小的 JSON 文件，不是数据库。

放在 AHH 仓库自己的 ``.ahh/`` 目录（已 gitignore），因此既不进项目、也不进用户
级配置，仓库整体搬走后跟着走。文件损坏、不可写、目录不存在时一律降级成"没有
最近项目"，不抛异常、不挡 UI 启动。
"""

from __future__ import annotations

import json
import os

from ..store import _atomic_write

FILE_NAME = "ui-recent.json"
MAX_ENTRIES = 10


def default_path(repo_root: str) -> str:
    return os.path.join(os.path.abspath(repo_root), ".ahh", FILE_NAME)


def _key(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def load(path: str) -> list[str]:
    """Existing entries, newest first. Never raises."""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    if isinstance(loaded, dict):
        loaded = loaded.get("projects")
    if not isinstance(loaded, list):
        return []
    seen = set()
    items: list[str] = []
    for entry in loaded:
        if not isinstance(entry, str) or not entry.strip():
            continue
        value = entry.strip()
        key = _key(value)
        if key in seen:
            continue
        seen.add(key)
        items.append(value)
        if len(items) >= MAX_ENTRIES:
            break
    return items


def _save(path: str, items: list[str]) -> None:
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    payload = {"version": 1, "projects": items}
    _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def remember(path: str, project: str, *, max_entries: int = MAX_ENTRIES) -> list[str]:
    """Move ``project`` to the front and persist. Returns the new list.

    A write failure is swallowed on purpose: a read-only checkout must still be
    usable, and the in-memory list is what the caller gets back either way.
    """
    project = (project or "").strip()
    current = load(path)
    if project:
        key = _key(project)
        current = [item for item in current if _key(item) != key]
        current.insert(0, os.path.abspath(project))
    current = current[: max(1, int(max_entries))]
    try:
        _save(path, current)
    except OSError:
        pass
    return current


def forget(path: str, project: str) -> list[str]:
    """Drop one entry (the project directory itself is never touched)."""
    key = _key(project)
    items = [item for item in load(path) if _key(item) != key]
    try:
        _save(path, items)
    except OSError:
        pass
    return items
