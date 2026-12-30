"""Optional, non-authoritative session association for a handoff revision.

Why a side file and not a protocol field
---------------------------------------
``ahh/1`` already carries ``session`` in ``ahh-meta``; when the source agent saves
with ``--session`` that value *is* the durable record and nothing here is needed.
This module only covers the remaining case: the session was learned later (a user
pasting it into the UI, a host that reported it after the save) and rewriting
``CURRENT.md`` to add it would break ``body_hash``.

So the record lives in ``.handoff/.state/assoc.json`` — outside every handoff
document, never parsed as content, never a source of trust:

* it is keyed by ``(task_id, revision)`` so a later revision cannot inherit an older
  session by accident;
* it always reports ``authentication: "none"``; a session ID is a trace value, not an
  identity proof, and nothing in AHH verifies it;
* it is a single capped JSON file, not a database, and it degrades to "no record"
  instead of failing a read when the file is corrupt.
"""

from __future__ import annotations

import json
import os

from .store import _atomic_write, _inside, Store, validate_task_id

ASSOC_FILE = "assoc.json"
MAX_ENTRIES = 100


def path(store: Store) -> str:
    return os.path.join(store.state_dir, ASSOC_FILE)


def _load(store: Store) -> dict:
    target = path(store)
    if not os.path.isfile(target):
        return {"version": 1, "authentication": "none", "entries": []}
    try:
        with open(target, "r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return {"version": 1, "authentication": "none", "entries": []}
    if not isinstance(loaded, dict) or not isinstance(loaded.get("entries"), list):
        return {"version": 1, "authentication": "none", "entries": []}
    loaded.setdefault("version", 1)
    loaded["authentication"] = "none"
    return loaded


def record(
    store: Store,
    task_id: str,
    revision: int,
    *,
    source_agent: str | None = None,
    session: str | None = None,
    note: str | None = None,
) -> dict:
    """Add or replace the entry for ``(task_id, revision)`` and return it."""
    task = validate_task_id(task_id)
    target = path(store)
    if not _inside(store.state_dir, target):
        raise ValueError("assoc file escapes the state directory")
    if not os.path.isdir(store.state_dir):
        os.makedirs(store.state_dir, exist_ok=True)

    entry = {
        "task_id": task,
        "revision": int(revision),
        "project_root": store.root,
        "source_agent": (source_agent or "").strip() or None,
        "session": (session or "").strip() or None,
        "note": (note or "").strip() or None,
        "authentication": "none",
    }
    if not entry["session"] and not entry["source_agent"]:
        return entry  # nothing worth remembering

    data = _load(store)
    kept = [item for item in data["entries"]
            if not (item.get("task_id") == task and item.get("revision") == int(revision))]
    kept.append(entry)
    data["entries"] = kept[-MAX_ENTRIES:]
    _atomic_write(target, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return entry


def lookup(store: Store, task_id: str, revision: int | None = None) -> dict | None:
    """Entry for an exact revision, or ``None``. Never guesses a nearby revision."""
    try:
        task = validate_task_id(task_id)
    except ValueError:
        return None
    data = _load(store)
    for item in reversed(data["entries"]):
        if item.get("task_id") != task:
            continue
        if revision is not None and item.get("revision") != int(revision):
            continue
        return dict(item)
    return None
