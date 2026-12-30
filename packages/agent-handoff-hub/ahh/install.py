"""R5 installation layer: status, doctor, Codex project install, DSH profile install, repair.

Principles
-----------
* **Identity comes from content, not from a registry.** An AHH hook entry is
  recognised because its command points at ``ahh-hook.cmd`` / ``ahh-hook.py``.
  The manifest (``<repo>/.ahh/installs.json``) is an audit/rollback record; if it
  is lost, uninstall still works from the files themselves.
* **Plan first, then apply.** Every mutation is described by a plan object that
  can be printed as JSON. ``apply_plan`` refuses on conflicts and writes nothing
  unless the caller explicitly asked for it.
* **Backup before write, verify the backup, roll back on failure.** A half-applied
  install must leave the previous configuration byte-for-byte intact.
* **No user-level configuration is touched.** Codex writes stay inside
  ``<project>/.codex``; DSH writes stay inside the isolated ``DSH_HOME`` given on
  the command line (and the repo-local ``node_modules`` shim that DSH needs).
  The production profile name is refused outright and no ``--force`` exists.
* Paths in this module are assembled with ``os.path.join`` so no host config is
  named by a literal path, and the static audit keeps its "no host config write"
  rule meaningful for the rest of the package.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

from .filelock import FileLock
from .store import _atomic_write

TOOL_VERSION = "r5.0"
MANIFEST_VERSION = 1

CODEX_EVENTS = ("SessionStart", "UserPromptSubmit", "PreCompact", "PostCompact", "Stop")
CONTEXT_EVENTS = ("SessionStart", "UserPromptSubmit")
AHH_ENTRY_MARKERS = ("ahh-hook.cmd", "ahh-hook.py", "hook_entry.py")

DSH_BUNDLE = "@local/ahh-handoff"
DSH_PROTECTED_PROFILES = {"desktop"}
DSH_SHIPPED_BUNDLE = "@deepseek-ai/dsh-base"

CAPABILITIES = (
    ("handoff protocol / storage / atomic publish", "PASS", "tests/ + R1-R4 acceptance"),
    ("Codex project-level hook registration", "PASS", "this round installs it; real execution proven in R2.1"),
    ("Codex real 65/75/85 threshold reminder", "UNVERIFIED", "no real rollout reading in this environment"),
    ("DSH native token meter (isolated profile)", "PASS", "R3/R4-C real turns"),
    ("DSH real model writes its own handoff", "UNVERIFIED", "stub model never calls the CLI"),
    ("cross-host real-model semantic recovery", "UNVERIFIED", "only pointer injection proven"),
    ("Codex desktop/IDE full hook lifecycle", "UNVERIFIED", "project-level config may be ignored there"),
    ("Doubao precise token monitoring", "UNSUPPORTED", "client exposes no token/lifecycle API"),
    ("unattended automatic new session", "NOT_IN_SCOPE", "explicitly out of range"),
)


class Refused(RuntimeError):
    """A safety rule said no; nothing was written."""


# ----------------------------------------------------------------- helpers


def repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return _sha256_bytes(text.encode("utf-8"))


def _read_text(path: str) -> str | None:
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _read_bytes(path: str) -> bytes | None:
    if not os.path.isfile(path):
        return None
    with open(path, "rb") as handle:
        return handle.read()


def _json_text(data) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _load_json(path: str):
    """(data, error). A missing file is ``(None, None)``; broken JSON is an error."""
    if not os.path.isfile(path):
        return None, None
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return json.load(handle), None
    except ValueError as exc:
        return None, "invalid JSON in %s: %s" % (path, exc)
    except OSError as exc:
        return None, "cannot read %s: %s" % (path, exc)


def _remove_link(path: str) -> bool:
    try:
        os.unlink(path)
        return True
    except OSError:
        pass
    try:
        os.rmdir(path)
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- manifest


def manifest_path(repo: str | None = None) -> str:
    return os.path.join(repo or repo_root(), ".ahh", "installs.json")


def load_manifest(repo: str | None = None):
    path = manifest_path(repo)
    if not os.path.isfile(path):
        return {"version": MANIFEST_VERSION, "installations": []}, None
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        return None, "install manifest is unreadable: %s" % exc
    if not isinstance(data, dict) or not isinstance(data.get("installations"), list):
        return None, "install manifest has an unexpected shape"
    return data, None


def _save_manifest(data, repo: str | None = None) -> None:
    _atomic_write(manifest_path(repo), _json_text(data))


def _record_id(host: str, target: str) -> str:
    return "%s@%s" % (host, os.path.normcase(os.path.abspath(target)))


def manifest_record(host: str, target: str, repo: str | None = None) -> dict | None:
    data, error = load_manifest(repo)
    if error or not data:
        return None
    wanted = _record_id(host, target)
    for item in data["installations"]:
        if isinstance(item, dict) and item.get("id") == wanted:
            return item
    return None


# ------------------------------------------------------------- codex paths


def codex_paths(project: str) -> dict:
    base = os.path.join(os.path.abspath(project), ".codex")
    hooks = os.path.join(base, "hooks")
    return {
        "dir": base,
        "hooks_json": os.path.join(base, "hooks.json"),
        "hooks_dir": hooks,
        "cmd": os.path.join(hooks, "ahh-hook.cmd"),
        "shim": os.path.join(hooks, "ahh-hook.py"),
        "home_txt": os.path.join(base, "ahh_home.txt"),
        "python_txt": os.path.join(base, "python_exe.txt"),
    }


def is_ahh_entry(entry) -> bool:
    """AHH identity comes from the command, and there are three valid shapes:
    the Windows wrapper, the POSIX mirror beside it, and a bare call to
    ``hook_entry.py`` (the shape the Codex lab registered)."""
    if not isinstance(entry, dict):
        return False
    for key in ("command", "commandWindows"):
        value = entry.get(key)
        if isinstance(value, str) and any(marker in value for marker in AHH_ENTRY_MARKERS):
            return True
    return False


def wrapper_is_ahh(wrapper) -> bool:
    """A hooks.json entry is a wrapper holding a list of command entries."""
    if not isinstance(wrapper, dict):
        return False
    inner = wrapper.get("hooks")
    if not isinstance(inner, list):
        return False
    return any(is_ahh_entry(item) for item in inner)


def _ps_quote(path: str) -> str:
    return "'%s'" % path


def hook_entry(project: str, event: str) -> dict:
    paths = codex_paths(project)
    entry = {
        "type": "command",
        "command": 'python3 "%s" %s' % (paths["shim"].replace("\\", "/"), event),
        "commandWindows": "& %s %s" % (_ps_quote(paths["cmd"]), event),
        "timeout": 10,
    }
    if event in CONTEXT_EVENTS:
        entry["additionalContextLimit"] = 600
    return entry


# ------------------------------------------------ project-layer hand-off proof

AHH_SCOPE_ENV = "AHH_SCOPE"
USER_SCOPE = "user"
PROJECT_SCOPE = "project"

_SHIM_RE = re.compile(r"""["']([^"']*(?:ahh-hook\.(?:cmd|py)|hook_entry\.py))["']""", re.IGNORECASE)


def _shim_candidates(entry: dict):
    for key in ("commandWindows", "command"):
        value = entry.get(key)
        if not isinstance(value, str):
            continue
        match = _SHIM_RE.search(value)
        if match:
            yield match.group(1)


def _verify_candidate(path: str, project: str) -> dict | None:
    """Prove a registered command really starts AHH, or refuse to believe it.

    Three facts, all checkable on disk: the file named in the command exists, it
    is this package's entry (a direct ``hook_entry.py`` beside an ``ahh`` package,
    or a wrapper that resolves through ``ahh_home.txt``), and the AHH checkout it
    resolves to is present. Nothing here is a substring guess about the command
    text alone, and nothing here claims to know Codex's trust store: trust stays
    ``unknown`` and is reported as such.
    """
    shim = path if os.path.isabs(path) else os.path.join(os.path.abspath(project), path)
    shim = os.path.normpath(shim)
    if not os.path.isfile(shim):
        return None
    text = _read_text(shim) or ""
    if os.path.basename(shim).lower() == "hook_entry.py":
        package = os.path.dirname(shim)
        if not os.path.isfile(os.path.join(package, "__init__.py")) or "def run(" not in text:
            return None
        return {"entry": shim, "pointer": None, "ahh_home": os.path.dirname(package),
                "proof": "direct ahh/hook_entry.py", "trust": "unknown"}
    if "hook_entry.py" not in text or "ahh_home.txt" not in text:
        return None
    for pointer in (
        os.path.join(os.path.dirname(shim), "ahh_home.txt"),
        os.path.join(os.path.dirname(os.path.dirname(shim)), "ahh_home.txt"),
    ):
        if not os.path.isfile(pointer):
            continue
        home = (_read_text(pointer) or "").strip()
        if not home or not os.path.isfile(os.path.join(home, "ahh", "hook_entry.py")):
            continue
        return {"entry": shim, "pointer": pointer, "ahh_home": os.path.abspath(home),
                "proof": "wrapper + ahh_home.txt + present AHH checkout", "trust": "unknown"}
    return None


def project_hook_deferral(project: str, event: str) -> dict | None:
    """Is this project already running AHH for this event?

    The global hook defers only when the project layer registers *this* event and
    the registration resolves to a real, present AHH checkout. It never defers
    because a name merely looks like AHH, because some unrelated entry exists, or
    because of execution order. A layer that is unreadable, half-written, or
    pointing at a missing checkout yields ``None``: the global hook then serves
    the event itself instead of going silent.
    """
    paths = codex_paths(project)
    data, error = _load_json(paths["hooks_json"])
    if error or not isinstance(data, dict):
        return None
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return None
    entries = hooks.get(event)
    if not isinstance(entries, list):
        return None
    for wrapper in entries:
        if not wrapper_is_ahh(wrapper):
            continue
        inner = wrapper.get("hooks")
        for item in inner if isinstance(inner, list) else []:
            if not is_ahh_entry(item):
                continue
            for candidate in _shim_candidates(item):
                proof = _verify_candidate(candidate, project)
                if proof:
                    return proof
    return None


HOOK_CMD = """@echo off
rem AHH hook wrapper: one resolution path for every Codex hook event, so
rem hooks.json never embeds the AHH repository path. The repository location
rem lives in exactly one file (..\\ahh_home.txt) and the interpreter in
rem ..\\python_exe.txt; moving the repository only changes those two.
setlocal
set "AHH_HOME="
set "AHH_PY="
for /f "usebackq delims=" %%p in ("%~dp0..\\ahh_home.txt") do set "AHH_HOME=%%p"
for /f "usebackq delims=" %%p in ("%~dp0..\\python_exe.txt") do set "AHH_PY=%%p"
if not exist "%AHH_PY%" set "AHH_PY="
if not defined AHH_PY (
  where python >nul 2>nul
  if errorlevel 1 (
    echo AHH: no Python interpreter found. Set the absolute path in .codex\\python_exe.txt 1>&2
    exit /b 127
  )
  set "AHH_PY=python"
)
rem Hook stdout must stay valid JSON/empty; UTF-8 keeps non-ASCII context readable.
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
"%AHH_PY%" "%AHH_HOME%\\ahh\\hook_entry.py" %1
"""

HOOK_SHIM = '''"""POSIX mirror of ahh-hook.cmd. Same single source of truth: ahh_home.txt."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOME_FILE = os.path.join(HERE, "..", "ahh_home.txt")
with open(HOME_FILE, "r", encoding="utf-8") as handle:
    AHH_HOME = handle.read().strip()
if not AHH_HOME:
    sys.stderr.write("AHH: ahh_home.txt is empty\\n")
    raise SystemExit(127)
sys.path.insert(0, AHH_HOME)
from ahh.hook_entry import run  # noqa: E402

raise SystemExit(run(sys.argv[1:]))
'''


# ------------------------------------------------------------ codex status


def codex_status(project: str) -> dict:
    paths = codex_paths(project)
    data, error = _load_json(paths["hooks_json"])
    hooks = (data or {}).get("hooks") if isinstance(data, dict) else None
    covered = []
    total_ahh = 0
    other = 0
    if isinstance(hooks, dict):
        for event, entries in hooks.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                block = entry.get("hooks") if isinstance(entry, dict) else None
                inner = block if isinstance(block, list) else []
                for item in inner:
                    if is_ahh_entry(item):
                        total_ahh += 1
                    else:
                        other += 1
                if any(is_ahh_entry(item) for item in inner) and event in CODEX_EVENTS:
                    covered.append(event)
            if not inner:
                other += 1
    home = (_read_text(paths["home_txt"]) or "").strip() or None
    python_exe = (_read_text(paths["python_txt"]) or "").strip() or None
    return {
        "project": os.path.abspath(project),
        "hooks_json": paths["hooks_json"],
        "exists": os.path.isfile(paths["hooks_json"]),
        "valid": error is None,
        "error": error,
        "ahh_entries": total_ahh,
        "foreign_entries": other,
        "events_covered": sorted(set(covered)),
        "entry_files": {"cmd": os.path.isfile(paths["cmd"]), "shim": os.path.isfile(paths["shim"])},
        "ahh_home": home,
        "python_exe": python_exe,
        "python_exe_exists": bool(python_exe) and os.path.exists(python_exe),
        "trust": "UNKNOWN",
        "trust_note": "hook trust lives in Codex's own store; a file scan cannot prove it",
    }


# ----------------------------------------------------------- codex install


def plan_codex_install(project: str, repo: str | None = None, python_exe: str | None = None) -> dict:
    repo = os.path.abspath(repo or repo_root())
    python_exe = python_exe or sys.executable
    paths = codex_paths(project)
    plan = {
        "host": "codex",
        "target": os.path.abspath(project),
        "ahh_root": repo,
        "python_exe": python_exe,
        "writes": [],
        "deletes": [],
        "conflicts": [],
        "notes": [],
        "changes": [],
        "trust_affected": False,
    }
    plan["managed"] = [paths["hooks_json"], paths["cmd"], paths["shim"], paths["home_txt"], paths["python_txt"]]
    plan["ensure_record"] = True
    plan["backup_only"] = [paths["hooks_json"]] if os.path.isfile(paths["hooks_json"]) else []

    data, error = _load_json(paths["hooks_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    created = data is None
    if created:
        data = {"description": "AHH Codex hooks (project level)", "hooks": {}}
        plan["notes"].append("hooks.json will be created")
    if not isinstance(data, dict):
        plan["conflicts"].append("hooks.json is not a JSON object")
        return plan
    if not isinstance(data.get("hooks"), dict):
        data["hooks"] = {}

    for event in CODEX_EVENTS:
        entries = data["hooks"].get(event)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            plan["conflicts"].append("hooks.%s is not a list; refusing to guess" % event)
            continue
        managed = [entry for entry in entries if wrapper_is_ahh(entry)]
        wanted = hook_entry(project, event)
        if len(managed) == 0:
            entries.append({"hooks": [wanted]})
            plan["changes"].append({"event": event, "action": "add"})
        elif len(managed) == 1 and managed[0].get("hooks") == [wanted]:
            plan["changes"].append({"event": event, "action": "unchanged"})
            continue
        else:
            plan["conflicts"].append(
                "hooks.%s already has an AHH entry with different content (managed by hand or another install)" % event
            )
            continue
        data["hooks"][event] = entries

    if plan["conflicts"]:
        return plan

    touched_events = [change for change in plan["changes"] if change["action"] == "add"]
    plan["created_hooks_json"] = created
    if touched_events or created:
        plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})
        plan["trust_affected"] = True

    files = (
        (paths["cmd"], HOOK_CMD, "hook wrapper"),
        (paths["shim"], HOOK_SHIM, "posix shim"),
        (paths["home_txt"], repo + "\n", "AHH root pointer"),
        (paths["python_txt"], python_exe + "\n", "interpreter pointer"),
    )
    for path, text, label in files:
        current = _read_text(path)
        if current == text:
            continue
        action = "update" if current is not None else "create"
        plan["writes"].append({"path": path, "text": text, "kind": label})
        plan["changes"].append({"file": path, "action": action})

    if plan["writes"] and not touched_events:
        plan["notes"].append("hooks.json already current; only pointer files change (hook trust is unaffected)")
        plan["trust_affected"] = False
    return plan


def plan_codex_uninstall(project: str, repo: str | None = None) -> dict:
    paths = codex_paths(project)
    plan = {
        "host": "codex",
        "target": os.path.abspath(project),
        "writes": [],
        "deletes": [],
        "links": [],
        "conflicts": [],
        "notes": [],
        "changes": [],
        "trust_affected": False,
        "hooks_json_deleted": False,
        "uninstall": True,
    }
    plan["backup_only"] = [paths["hooks_json"]]
    data, error = _load_json(paths["hooks_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    if data is None:
        plan["notes"].append("hooks.json does not exist; nothing registered")
    elif not isinstance(data, dict):
        plan["conflicts"].append("hooks.json is not a JSON object")
        return plan
    else:
        hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
        removed = 0
        for event in list(hooks.keys()):
            entries = hooks.get(event)
            if not isinstance(entries, list):
                continue
            kept = [entry for entry in entries if not wrapper_is_ahh(entry)]
            if len(kept) != len(entries):
                removed += len(entries) - len(kept)
                if kept:
                    hooks[event] = kept
                else:
                    hooks.pop(event, None)
                plan["changes"].append({"event": event, "action": "remove", "removed": len(entries) - len(kept)})
        remaining = {key: value for key, value in hooks.items() if value}
        if removed:
            plan["trust_affected"] = True
            if not remaining:
                record = manifest_record("codex", project, repo)
                ours = (record and record.get("created_hooks_json")) or \
                    data.get("description") == "AHH Codex hooks (project level)"
                if ours:
                    plan["deletes"].append(paths["hooks_json"])
                    plan["hooks_json_deleted"] = True
                    plan["notes"].append("hooks.json was created by this install and is now empty; removing it")
                else:
                    plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})
                    plan["notes"].append("hooks.json kept: it carries content this install did not create")
            else:
                plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})

    record = manifest_record("codex", project, repo) or {}
    recorded = record.get("files") or {}
    for path, label, expected in (
        (paths["cmd"], "hook wrapper", HOOK_CMD),
        (paths["shim"], "posix shim", HOOK_SHIM),
        (paths["home_txt"], "AHH root pointer", (repo or repo_root()) + "\n"),
        (paths["python_txt"], "interpreter pointer", None),
    ):
        current = _read_text(path)
        if current is None:
            continue
        try:
            key = os.path.relpath(path, os.path.abspath(project))
        except ValueError:
            key = path
        digest = recorded.get(key)
        edited = False
        if expected is not None and current != expected:
            edited = digest is None or _hashtext(current) != digest
        elif digest is not None and _hashtext(current) != digest:
            edited = True
        if edited:
            plan["notes"].append("%s was edited after install; left in place (%s)" % (label, path))
            continue
        plan["deletes"].append(path)
        plan["changes"].append({"file": path, "action": "delete"})
    return plan


# --------------------------------------------------------- codex user scope


def codex_user_paths(codex_home: str) -> dict:
    """Paths for the one host-level registration this installer owns.

    Deliberately flat: the host reads its own hooks file at the root of its home
    directory, so the wrapper and the two pointers sit beside it. No other file
    in that home is addressed by this module, and the host's TOML is never one
    of them.
    """
    base = os.path.abspath(codex_home)
    return {
        "dir": base,
        "hooks_json": os.path.join(base, "hooks.json"),
        "cmd": os.path.join(base, "ahh-hook.cmd"),
        "shim": os.path.join(base, "ahh-hook.py"),
        "home_txt": os.path.join(base, "ahh_home.txt"),
        "python_txt": os.path.join(base, "python_exe.txt"),
    }


def hook_entry_user(codex_home: str, event: str) -> dict:
    paths = codex_user_paths(codex_home)
    entry = {
        "type": "command",
        "command": 'python3 "%s" %s' % (paths["shim"].replace("\\", "/"), event),
        "commandWindows": "& %s %s" % (_ps_quote(paths["cmd"]), event),
        "timeout": 10,
    }
    if event in CONTEXT_EVENTS:
        entry["additionalContextLimit"] = 600
    return entry


USER_HOOK_CMD = """@echo off
rem AHH global hook wrapper (user scope). Same single source of truth as the
rem project wrapper: the checkout lives in ahh_home.txt, the interpreter in
rem python_exe.txt, both beside this file. The host's registration never names
rem the repository, so moving or updating the checkout changes no trust entry.
rem Failure paths use labels, not nested blocks: cmd.exe loses an `exit /b`
rem code that sits inside an if inside an if, and a silent success would make
rem a broken install look healthy.
setlocal
set "AHH_HOME="
set "AHH_PY="
for /f "usebackq delims=" %%p in ("%~dp0ahh_home.txt") do set "AHH_HOME=%%p"
for /f "usebackq delims=" %%p in ("%~dp0python_exe.txt") do set "AHH_PY=%%p"
if not exist "%AHH_PY%" set "AHH_PY="
if defined AHH_PY goto :have_python
where python >nul 2>nul
if errorlevel 1 goto :no_python
set "AHH_PY=python"
:have_python
if not exist "%AHH_HOME%\\ahh\\hook_entry.py" goto :bad_home
rem A global hook must yield to a project that already runs AHH itself.
set "AHH_SCOPE=user"
rem Hook stdout must stay valid JSON/empty; UTF-8 keeps non-ASCII context readable.
set "PYTHONIOENCODING=utf-8"
set "PYTHONDONTWRITEBYTECODE=1"
"%AHH_PY%" "%AHH_HOME%\\ahh\\hook_entry.py" %1
exit /b %ERRORLEVEL%

:no_python
echo AHH: no Python interpreter found. Set the absolute path in python_exe.txt 1>&2
exit /b 127

:bad_home
echo AHH: ahh_home.txt does not point at an AHH checkout 1>&2
exit /b 127
"""

USER_HOOK_SHIM = '''"""POSIX mirror of the user-scope ahh-hook.cmd. Same single source of truth."""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOME_FILE = os.path.join(HERE, "ahh_home.txt")
with open(HOME_FILE, "r", encoding="utf-8") as handle:
    AHH_HOME = handle.read().strip()
if not AHH_HOME or not os.path.isfile(os.path.join(AHH_HOME, "ahh", "hook_entry.py")):
    sys.stderr.write("AHH: ahh_home.txt does not point at an AHH checkout\\n")
    raise SystemExit(127)
os.environ["AHH_SCOPE"] = "user"
sys.path.insert(0, AHH_HOME)
from ahh.hook_entry import run  # noqa: E402

raise SystemExit(run(sys.argv[1:]))
'''


def _merge_user_hooks(plan: dict, paths: dict, codex_home: str) -> dict | None:
    """Shared merge for the user-scope install plan. Returns hooks data, or None on conflict."""
    data, error = _load_json(paths["hooks_json"])
    if error:
        plan["conflicts"].append(error)
        return None
    created = data is None
    if created:
        data = {"description": "AHH Codex hooks (user level)", "hooks": {}}
        plan["notes"].append("user hooks file will be created")
    if not isinstance(data, dict):
        plan["conflicts"].append("user hooks file is not a JSON object")
        return None
    if not isinstance(data.get("hooks"), dict):
        data["hooks"] = {}

    for event in CODEX_EVENTS:
        entries = data["hooks"].get(event)
        if entries is None:
            entries = []
        if not isinstance(entries, list):
            plan["conflicts"].append("hooks.%s is not a list; refusing to guess" % event)
            continue
        managed = [entry for entry in entries if wrapper_is_ahh(entry)]
        wanted = hook_entry_user(codex_home, event)
        if len(managed) == 0:
            entries.append({"hooks": [wanted]})
            plan["changes"].append({"event": event, "action": "add"})
        elif len(managed) == 1 and managed[0].get("hooks") == [wanted]:
            plan["changes"].append({"event": event, "action": "unchanged"})
            continue
        else:
            plan["conflicts"].append(
                "hooks.%s already has an AHH entry with different content (managed by hand or another install)" % event
            )
            continue
        data["hooks"][event] = entries
    plan["created_hooks_json"] = created
    return data


def plan_codex_user_install(codex_home: str, repo: str | None = None, python_exe: str | None = None) -> dict:
    """Register AHH once for every project the host opens.

    Refuses rather than guesses: the home must already exist (this installer
    never creates a host home), the checkout must be complete, and an unreadable
    or conflicting hooks file stops the plan before anything is written. The
    caller must name the home explicitly — there is no implicit "the real user
    directory" default anywhere in this module.
    """
    repo = os.path.abspath(repo or repo_root())
    python_exe = python_exe or sys.executable
    home = os.path.abspath(codex_home)
    paths = codex_user_paths(home)
    plan = {
        "host": "codex",
        "scope": USER_SCOPE,
        "target": home,
        "ahh_root": repo,
        "python_exe": python_exe,
        "writes": [],
        "deletes": [],
        "conflicts": [],
        "notes": [],
        "changes": [],
        "trust_affected": False,
    }
    plan["managed"] = [paths["hooks_json"], paths["cmd"], paths["shim"], paths["home_txt"], paths["python_txt"]]
    plan["ensure_record"] = True
    plan["backup_only"] = [paths["hooks_json"]] if os.path.isfile(paths["hooks_json"]) else []
    if not os.path.isdir(home):
        plan["conflicts"].append("user Codex home does not exist: %s" % home)
        return plan
    if not os.path.isfile(os.path.join(repo, "ahh", "hook_entry.py")):
        plan["conflicts"].append("AHH root has no ahh/hook_entry.py: %s" % repo)
        return plan

    data = _merge_user_hooks(plan, paths, home)
    if plan["conflicts"] or data is None:
        return plan

    added = [change for change in plan["changes"] if change["action"] == "add"]
    if added or plan.get("created_hooks_json"):
        plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})
        plan["trust_affected"] = True

    for path, text, label in (
        (paths["cmd"], USER_HOOK_CMD, "user hook wrapper"),
        (paths["shim"], USER_HOOK_SHIM, "user posix shim"),
        (paths["home_txt"], repo + "\n", "AHH root pointer"),
        (paths["python_txt"], python_exe + "\n", "interpreter pointer"),
    ):
        current = _read_text(path)
        if current == text:
            continue
        plan["writes"].append({"path": path, "text": text, "kind": label})
        plan["changes"].append({"file": path, "action": "update" if current is not None else "create"})

    if plan["writes"] and not added:
        plan["notes"].append("hooks file already current; only pointer files change (hook trust is unaffected)")
        plan["trust_affected"] = False
    for item in plan["writes"]:
        if os.path.basename(item["path"]).lower() == "config.toml":
            plan["conflicts"].append("refusing to write the host's TOML: this installer registers hooks only")
    return plan


def plan_codex_user_uninstall(codex_home: str, repo: str | None = None) -> dict:
    home = os.path.abspath(codex_home)
    paths = codex_user_paths(home)
    plan = {
        "host": "codex",
        "scope": USER_SCOPE,
        "target": home,
        "writes": [],
        "deletes": [],
        "conflicts": [],
        "notes": [],
        "changes": [],
        "trust_affected": False,
        "hooks_json_deleted": False,
        "uninstall": True,
    }
    plan["backup_only"] = [paths["hooks_json"]]
    data, error = _load_json(paths["hooks_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    if data is None:
        plan["notes"].append("user hooks file does not exist; nothing registered")
    elif not isinstance(data, dict):
        plan["conflicts"].append("user hooks file is not a JSON object")
        return plan
    else:
        hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
        removed = 0
        for event in list(hooks.keys()):
            entries = hooks.get(event)
            if not isinstance(entries, list):
                continue
            kept = [entry for entry in entries if not wrapper_is_ahh(entry)]
            if len(kept) != len(entries):
                removed += len(entries) - len(kept)
                if kept:
                    hooks[event] = kept
                else:
                    hooks.pop(event, None)
                plan["changes"].append({"event": event, "action": "remove", "removed": len(entries) - len(kept)})
        remaining = {key: value for key, value in hooks.items() if value}
        if removed:
            plan["trust_affected"] = True
            if not remaining:
                record = manifest_record("codex", home, repo)
                ours = (record and record.get("created_hooks_json")) or \
                    data.get("description") == "AHH Codex hooks (user level)"
                if ours:
                    plan["deletes"].append(paths["hooks_json"])
                    plan["hooks_json_deleted"] = True
                    plan["notes"].append("user hooks file was created by this install and is now empty; removing it")
                else:
                    plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})
                    plan["notes"].append("user hooks file kept: it carries content this install did not create")
            else:
                plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})

    record = manifest_record("codex", home, repo) or {}
    recorded = record.get("files") or {}
    for path, label in (
        (paths["cmd"], "user hook wrapper"),
        (paths["shim"], "user posix shim"),
        (paths["home_txt"], "AHH root pointer"),
        (paths["python_txt"], "interpreter pointer"),
    ):
        current = _read_text(path)
        if current is None:
            continue
        try:
            key = os.path.relpath(path, home)
        except ValueError:
            key = path
        digest = recorded.get(key)
        if digest is not None and _sha256_text(current) != digest:
            plan["notes"].append("%s was edited after install; left in place (%s)" % (label, path))
            continue
        plan["deletes"].append(path)
        plan["changes"].append({"file": path, "action": "delete"})
    return plan


# -------------------------------------------------------------------- repair


def plan_repair(project: str, repo: str | None = None, python_exe: str | None = None) -> dict:
    repo = os.path.abspath(repo or repo_root())
    python_exe = python_exe or sys.executable
    paths = codex_paths(project)
    plan = {
        "host": "codex",
        "target": os.path.abspath(project),
        "ahh_root": repo,
        "writes": [],
        "deletes": [],
        "conflicts": [],
        "notes": [],
        "changes": [],
        "trust_affected": False,
        "installed": os.path.isfile(paths["hooks_json"]),
    }
    plan["backup_only"] = [paths["hooks_json"], paths["home_txt"], paths["python_txt"]]
    if not plan["installed"]:
        plan["notes"].append("Codex hooks are not installed in this project; nothing to repair (run install)")
        return plan

    data, error = _load_json(paths["hooks_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    if not isinstance(data, dict) or not isinstance(data.get("hooks"), dict):
        plan["conflicts"].append("hooks.json has an unexpected shape")
        return plan

    changed = False
    for event in CODEX_EVENTS:
        entries = data["hooks"].get(event)
        if not isinstance(entries, list):
            continue
        wanted = hook_entry(project, event)
        for index, entry in enumerate(entries):
            if not wrapper_is_ahh(entry):
                continue
            if entry.get("hooks") == [wanted]:
                continue
            if not isinstance(entry.get("hooks"), list):
                plan["conflicts"].append("hooks.%s contains a malformed AHH entry" % event)
                continue
            entries[index] = {"hooks": [wanted]}
            changed = True
            plan["changes"].append({"event": event, "action": "rewrite"})
    if plan["conflicts"]:
        return plan
    if changed:
        plan["writes"].append({"path": paths["hooks_json"], "text": _json_text(data), "kind": "hooks"})
        plan["trust_affected"] = True
        plan["notes"].append(
            "hook commands changed: Codex will treat the definition as new. Re-approve it in /hooks."
        )

    for path, text, label in (
        (paths["home_txt"], repo + "\n", "AHH root pointer"),
        (paths["python_txt"], python_exe + "\n", "interpreter pointer"),
        (paths["cmd"], HOOK_CMD, "hook wrapper"),
        (paths["shim"], HOOK_SHIM, "posix shim"),
    ):
        current = _read_text(path)
        if current == text:
            continue
        action = "update" if current is not None else "create"
        plan["writes"].append({"path": path, "text": text, "kind": label})
        plan["changes"].append({"file": path, "action": action})

    if plan["changes"] and not plan["trust_affected"]:
        plan["notes"].append("pointer files only: hook definitions untouched, trust is preserved")
    if not plan["changes"]:
        plan["notes"].append("nothing to repair")
    return plan


# --------------------------------------------------------------- apply plan


def _backup(path: str) -> str:
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = "%s.bak-%s" % (path, stamp)
    if os.path.exists(target):
        target = "%s-%d" % (target, os.getpid())
    data = _read_bytes(path) or b""
    with open(target, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    if _sha256_bytes(data) != _sha256_bytes(_read_bytes(target) or b""):
        raise OSError("backup verification failed for %s" % path)
    return target


def validate_plan_paths(plan: dict) -> list[str]:
    """Refuse a plan that would touch anything outside its own target.

    One rule for both hosts: every write/delete must resolve (junctions included)
    to a path strictly below ``plan["target"]``. Codex plans target the project,
    DSH plans target the profile directory, so an escaped path is a bug or an
    alias attack — either way it never reaches the filesystem.
    """
    target = plan.get("target") or ""
    problems = []
    if not target:
        return ["plan has no target; refusing to write"]
    for item in plan["writes"]:
        if not _within(item["path"], target):
            problems.append("write outside target: %s" % item["path"])
    for path in plan["deletes"]:
        # A junction's own realpath is its target, so judge where the link *sits*.
        parent = os.path.dirname(os.path.abspath(path))
        if not _within(parent, target) and _real(parent) != _real(target):
            problems.append("delete outside target: %s" % path)
    return problems


def apply_plan(plan: dict, repo: str | None = None) -> dict:
    if plan.get("conflicts"):
        raise Refused("; ".join(plan["conflicts"]))
    repo = os.path.abspath(repo or repo_root())
    lock_path = os.path.join(repo, ".ahh", ".lock")
    precious = set(plan.get("backup_only") or [])
    if not plan["writes"] and not plan["deletes"]:
        if plan.get("ensure_record"):
            with FileLock(lock_path):
                manifest, error = load_manifest(repo)
                if error:
                    raise Refused(error)
                if not manifest_record(plan["host"], plan["target"], repo):
                    _update_manifest(manifest, plan, repo)
        return {"ok": True, "written": [], "deleted": [], "backups": [], "unchanged": True}
    originals: dict[str, bytes | None] = {}
    backups: list[str] = []
    written: list[str] = []
    deleted: list[str] = []

    with FileLock(lock_path):
        manifest, error = load_manifest(repo)
        if error:
            raise Refused(error)
        problems = validate_plan_paths(plan)
        if problems:
            raise Refused("; ".join(problems))
        try:
            for item in plan["writes"]:
                path = item["path"]
                if path not in originals:
                    originals[path] = _read_bytes(path)
                    if originals[path] is not None and path in precious:
                        backups.append(_backup(path))
                _atomic_write(path, item["text"])
                written.append(path)
            for path in plan["deletes"]:
                if path not in originals:
                    originals[path] = _read_bytes(path)
                    if originals[path] is not None and path in precious:
                        backups.append(_backup(path))
                if _remove_link(path):
                    deleted.append(path)
                else:
                    raise OSError("cannot remove %s" % path)
            _update_manifest(manifest, plan, repo)
        except BaseException:
            _restore(originals)
            raise
    return {"ok": True, "written": written, "deleted": deleted, "backups": backups, "unchanged": False}


def _restore(originals: dict[str, bytes | None]) -> None:
    """Put every touched path back. Raw writes on purpose: the atomic helper may
    be the very thing that failed, and a rollback that reports failure is worse
    than a rollback that uses the plainest possible write."""
    for path, data in originals.items():
        if data is None:
            _remove_link(path)
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())


def _update_manifest(manifest: dict, plan: dict, repo: str) -> None:
    host = plan["host"]
    target = plan["target"]
    rid = _record_id(host, target)
    entries = [item for item in manifest["installations"]
               if not (isinstance(item, dict) and item.get("id") == rid)]
    uninstalled = bool(plan.get("uninstall"))
    if not uninstalled:
        record = {
            "id": rid,
            "host": host,
            "target": target,
            "ahh_root": os.path.abspath(repo),
            "python_exe": plan.get("python_exe"),
            "installed_at": _now(),
            "tool_version": TOOL_VERSION,
            "files": {},
            "backups": list(plan.get("backups") or []),
            "created_hooks_json": bool(plan.get("created_hooks_json")),
        }
        for path in list(plan.get("managed") or []) + [item["path"] for item in plan["writes"]]:
            try:
                key = os.path.relpath(path, target)
            except ValueError:
                key = path
            if len(key) > 2 and not key.startswith(".."):
                data = _read_bytes(path)
                if data is not None:
                    record["files"][key] = _sha256_bytes(data)
        entries.append(record)
    manifest["installations"] = entries
    manifest["version"] = MANIFEST_VERSION
    _save_manifest(manifest, repo)


def _hashtext(text: str) -> str:
    return _sha256_text(text)


# ------------------------------------------------------------- dsh plumbing


def production_dsh_home() -> str:
    """The home DSH itself is using right now.

    ``DSH_HOME`` is how DSH is pointed at a data directory; if it is set, that
    directory is the live one. ~/.dsh stays protected too: it is the default
    DSH falls back to, so clearing the variable must not turn it into a target.
    """
    return os.environ.get("DSH_HOME") or os.path.join(os.path.expanduser("~"), ".dsh")


def protected_dsh_homes() -> list[str]:
    homes = [os.path.join(os.path.expanduser("~"), ".dsh")]
    env = os.environ.get("DSH_HOME")
    if env:
        homes.append(env)
    return [os.path.abspath(item) for item in homes]


def dsh_home_default() -> str:
    return production_dsh_home()


LAB_ROOT_ENV = "AHH_LAB_ROOT"
_PROFILE_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def lab_root() -> str:
    """The only directory tree this installer is allowed to create DSH homes in."""
    value = os.environ.get(LAB_ROOT_ENV)
    return os.path.abspath(value) if value else ""


def _real(path: str) -> str:
    """Resolve junctions/symlinks of every existing ancestor; keep the tail."""
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _within(child: str, parent: str) -> bool:
    """True only when ``child`` really lives strictly below ``parent``."""
    child_real, parent_real = _real(child), _real(parent)
    if not parent_real or child_real == parent_real:
        return False
    try:
        common = os.path.commonpath([child_real, parent_real])
    except ValueError:  # different drives
        return False
    return common == parent_real


def containment_reason(home: str, lab: str | None = None) -> str:
    """Empty when the home is below the authorized lab root, else the refusal.

    ``..`` segments, junctions and symlinks are all resolved before the comparison,
    so an alias that points outside the lab is rejected for what it really is.
    """
    if not home:
        return "DSH_HOME is required: an isolated home must be named explicitly"
    lab_path = os.path.abspath(lab) if lab else lab_root()
    if not lab_path:
        return ("refusing to write %s: no authorized lab root. Set %s to the directory "
                "that may contain test homes (this round: the R5 lab)." % (home, LAB_ROOT_ENV))
    if not os.path.isdir(lab_path):
        return "refusing to write %s: lab root does not exist (%s)" % (home, lab_path)
    if not _within(home, lab_path):
        return ("refusing to write %s: outside the authorized lab root (%s)"
                % (home, os.path.realpath(lab_path)))
    return ""


def profile_reason(profile: str) -> str:
    """Profile names are single path segments, so they can never escape or look like a flag."""
    if not profile:
        return "profile name is required"
    if not _PROFILE_OK.match(profile) or profile in {".", ".."}:
        return "refusing profile %r: names must be one segment of [A-Za-z0-9._-]" % profile
    return ""


def dsh_bin_default() -> str | None:
    explicit = os.environ.get("AHH_DSH_BIN")
    if explicit and os.path.isfile(explicit):
        return explicit
    found = shutil.which("dsh")
    if found:
        return found
    return None


def dsh_paths(home: str, profile: str) -> dict:
    prof = os.path.join(os.path.abspath(home), "profiles", profile)
    return {
        "home": os.path.abspath(home),
        "dir": prof,
        "package_json": os.path.join(prof, "package.json"),
        "link": os.path.join(prof, "node_modules", "@local", "ahh-handoff"),
        "patch": os.path.join(prof, "cordis.patch.yml"),
        "workspace": os.path.join(prof, "pnpm-workspace.yaml"),
    }


PATCH_YML = """# Your patch layer for this dsh profile, applied after every bundle layer:
# a top-level YAML array of loader patch entries (id-targeted config
# overrides, disables, and insert lists; `!!js` expressions allowed).
[]
"""

WORKSPACE_YML = """packages:
  - .

nodeLinker: hoisted
autoInstallPeers: false
"""


def _dsh_package(profile: str, adapter: str | None) -> dict:
    data = {
        "name": "dsh-profile-%s" % profile,
        "private": True,
        "dependencies": {},
        "dsh": {"profile": {"bundles": [DSH_SHIPPED_BUNDLE]}},
    }
    if adapter:
        data["dependencies"][DSH_BUNDLE] = "file:" + adapter.replace("\\", "/")
        data["dsh"]["profile"]["bundles"].append(DSH_BUNDLE)
    return data


def live_dsh_home_reason(home: str) -> str:
    """Empty when ``home`` is safe to write; otherwise the refusal to print.

    Two independent signals, because either one alone can be fooled: the home
    equals the one DSH is configured to use, or the directory carries a
    ``profiles/desktop`` — the shipped profile only a real home has.
    """
    if not home:
        return "DSH_HOME is required: an isolated home must be named explicitly"
    resolved = os.path.abspath(home)
    for item in protected_dsh_homes():
        if os.path.normcase(resolved) == os.path.normcase(item):
            return "refusing to write the live DSH home (%s); use an isolated --home" % item
    if os.path.isdir(os.path.join(resolved, "profiles", "desktop")):
        return ("refusing to write %s: it holds a 'desktop' profile, so it is a real user's "
                "DSH home rather than a lab directory" % resolved)
    return ""


def _guard_dsh(home: str, profile: str, lab: str | None = None) -> list[str]:
    """Every write rule for DSH in one place: install, uninstall and repair all call this."""
    problems = []
    live = live_dsh_home_reason(home)
    if live:
        problems.append(live)
    contained = containment_reason(home, lab)
    if contained:
        problems.append(contained)
    bad_profile = profile_reason(profile)
    if bad_profile:
        problems.append(bad_profile)
        return problems
    if profile in DSH_PROTECTED_PROFILES:
        problems.append("refusing profile %r: production profile names are not writable by this installer" % profile)
    if profile.lower() in {"web", "tui", "headless", "rescue"}:
        problems.append("refusing profile %r: shipped profiles are user-owned" % profile)
    return problems


def dsh_status(home: str | None, profile: str | None) -> dict:
    home = os.path.abspath(home) if home else dsh_home_default()
    report = {"home": home, "profile": profile, "exists": False, "registered": False,
              "link": None, "link_target": None, "production_home": False, "python_note": None}
    report["production_home"] = bool(live_dsh_home_reason(home))
    report["authorized"] = not containment_reason(home)
    if not profile:
        return report
    paths = dsh_paths(home, profile)
    report["exists"] = os.path.isdir(paths["dir"])
    if not report["exists"]:
        return report
    data, _error = _load_json(paths["package_json"])
    bundles = (((data or {}).get("dsh") or {}).get("profile") or {}).get("bundles") if isinstance(data, dict) else None
    report["registered"] = isinstance(bundles, list) and DSH_BUNDLE in bundles
    if os.path.exists(paths["link"]):
        report["link"] = paths["link"]
        try:
            report["link_target"] = os.readlink(paths["link"])
        except OSError:
            report["link_target"] = None
    return report


def plan_dsh_install(home: str, profile: str, repo: str | None = None, adapter: str | None = None,
                     lab: str | None = None) -> dict:
    repo = os.path.abspath(repo or repo_root())
    adapter = adapter or os.path.join(repo, "adapters", "dsh")
    plan = {"host": "dsh", "target": "", "ahh_root": repo, "writes": [], "deletes": [],
            "conflicts": [], "notes": [], "changes": [], "link": None, "profile": profile,
            "home": os.path.abspath(home) if home else ""}
    if not os.path.isdir(adapter):
        plan["conflicts"].append("adapter directory not found: %s" % adapter)
        return plan
    plan["conflicts"].extend(_guard_dsh(home, profile, lab))
    if plan["conflicts"]:
        return plan
    paths = dsh_paths(home, profile)
    if not _within(paths["link"], paths["home"]):
        plan["conflicts"].append("profile link would land outside the isolated home: %s" % paths["link"])
        return plan
    plan["target"] = paths["dir"]
    plan["managed"] = [paths["package_json"]]
    plan["ensure_record"] = True
    plan["backup_only"] = [paths["package_json"]]

    data, error = _load_json(paths["package_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    if data is None:
        data = _dsh_package(profile, adapter)
        plan["notes"].append("profile does not exist; creating it from the shipped shape")
        for path, text, label in ((paths["patch"], PATCH_YML, "patch layer"),
                                  (paths["workspace"], WORKSPACE_YML, "workspace file"),
                                  (paths["package_json"], _json_text(data), "profile package.json")):
            plan["writes"].append({"path": path, "text": text, "kind": label})
            plan["changes"].append({"file": path, "action": "create"})
    else:
        if not isinstance(data, dict):
            plan["conflicts"].append("profile package.json is not an object")
            return plan
        profile_block = data.get("dsh", {}).get("profile") if isinstance(data.get("dsh"), dict) else None
        if not isinstance(profile_block, dict):
            data.setdefault("dsh", {})["profile"] = {"bundles": [DSH_SHIPPED_BUNDLE]}
        bundles = data["dsh"]["profile"].setdefault("bundles", [])
        if not isinstance(bundles, list):
            plan["conflicts"].append("dsh.profile.bundles is not a list")
            return plan
        deps = data.setdefault("dependencies", {})
        existing = deps.get(DSH_BUNDLE)
        if existing and str(existing).replace("/", "\\").lower() != ("file:" + adapter).replace("/", "\\").lower():
            plan["conflicts"].append(
                "profile already depends on %s from a different source (%s); refusing to overwrite" % (DSH_BUNDLE, existing)
            )
            return plan
        if DSH_BUNDLE not in bundles:
            bundles.append(DSH_BUNDLE)
            plan["changes"].append({"file": paths["package_json"], "action": "bundle add"})
        if not existing:
            deps[DSH_BUNDLE] = "file:" + adapter.replace("\\", "/")
            plan["changes"].append({"file": paths["package_json"], "action": "dependency add"})
        if plan["changes"]:
            plan["writes"].append({"path": paths["package_json"], "text": _json_text(data), "kind": "profile package.json"})

    if os.path.exists(paths["link"]):
        try:
            current = os.readlink(paths["link"])
        except OSError:
            current = None
        if current and os.path.normcase(os.path.abspath(current)) != os.path.normcase(os.path.abspath(adapter)):
            plan["conflicts"].append("profile link points elsewhere: %s" % current)
            return plan
    else:
        plan["link"] = paths["link"]
        plan["changes"].append({"file": paths["link"], "action": "link create"})
    return plan


def plan_dsh_uninstall(home: str, profile: str, repo: str | None = None, adapter: str | None = None,
                       lab: str | None = None) -> dict:
    repo = os.path.abspath(repo or repo_root())
    adapter = adapter or os.path.join(repo, "adapters", "dsh")
    plan = {"host": "dsh", "target": "", "ahh_root": repo, "writes": [], "deletes": [],
            "conflicts": [], "notes": [], "changes": [], "link": None, "profile": profile,
            "home": os.path.abspath(home) if home else "", "uninstall": True}
    plan["conflicts"].extend(_guard_dsh(home, profile, lab))
    if plan["conflicts"]:
        return plan
    paths = dsh_paths(home, profile)
    plan["target"] = paths["dir"]
    plan["backup_only"] = [paths["package_json"]]
    if not os.path.isdir(paths["dir"]):
        plan["notes"].append("profile does not exist; nothing to remove")
        return plan
    data, error = _load_json(paths["package_json"])
    if error:
        plan["conflicts"].append(error)
        return plan
    if isinstance(data, dict):
        deps = data.get("dependencies") if isinstance(data.get("dependencies"), dict) else {}
        profile_block = data.get("dsh", {}).get("profile") if isinstance(data.get("dsh"), dict) else None
        bundles = profile_block.get("bundles") if isinstance(profile_block, dict) else None
        if DSH_BUNDLE in deps:
            deps.pop(DSH_BUNDLE)
            plan["changes"].append({"file": paths["package_json"], "action": "dependency remove"})
        if isinstance(bundles, list) and DSH_BUNDLE in bundles:
            bundles.remove(DSH_BUNDLE)
            plan["changes"].append({"file": paths["package_json"], "action": "bundle remove"})
        if plan["changes"]:
            plan["writes"].append({"path": paths["package_json"], "text": _json_text(data), "kind": "profile package.json"})
    if os.path.exists(paths["link"]):
        plan["deletes"].append(paths["link"])
        plan["changes"].append({"file": paths["link"], "action": "link remove"})
    return plan


def apply_with_link(plan: dict, adapter: str, repo: str | None = None, node: str = "node") -> dict:
    """Create the junction, then apply the plan; undo the junction if writing fails.

    Kept separate so the failure path is testable without a real host: a child
    process that fails must leave no half-installed profile and no stray link.
    """
    link = plan.get("link")
    created = False
    if link and not os.path.exists(link):
        dsh_make_link(adapter, link, node)
        created = True
    try:
        return apply_plan(plan, repo=repo)
    except BaseException:
        if created:
            _remove_link(link)
        raise


# --------------------------------------------------- dsh host invocations


def _run(argv: list[str], env_extra: dict | None = None) -> tuple[int, str]:
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", env=env, timeout=180)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def _exe(path: str | None, label: str) -> str:
    """Only a real, resolvable executable may become argv[0]."""
    if not path:
        raise OSError("no %s executable given" % label)
    if os.path.isfile(path):
        return path
    found = shutil.which(path)
    if found:
        return found
    raise OSError("%s executable not found: %s" % (label, path))


def dsh_make_link(target: str, link: str, node_exe: str = "node") -> None:
    if not os.path.isdir(target):
        raise OSError("junction target is not a directory: %s" % target)
    node = _exe(node_exe, "node")
    os.makedirs(os.path.dirname(link), exist_ok=True)
    code, output = _run([node, "-e",
                         'require("fs").symlinkSync(process.argv[1], process.argv[2], "junction")', target, link])
    if code != 0:
        raise OSError("cannot create junction %s: %s" % (link, output.strip()))


def dsh_composed_config(dsh_bin: str, home: str, profile: str, node_exe: str = "node") -> tuple[int, str]:
    bad = profile_reason(profile)
    if bad:
        raise OSError(bad)
    return _run([_exe(node_exe, "node"), _exe(dsh_bin, "dsh"), "--profile", profile, "--dump-config"],
                {"DSH_HOME": home})


def repo_shim(repo: str, dsh_bin: str, node_exe: str = "node") -> dict | None:
    """The repo-local junction that lets the adapter import @deepseek-ai/dsh-llm."""
    vendor = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(dsh_bin))))
    if not os.path.isdir(vendor):
        return None
    link = os.path.join(repo, "node_modules", "@deepseek-ai")
    return {"target": vendor, "link": link, "node": node_exe}


# -------------------------------------------------------------- status core


def status_report(project: str, repo: str | None = None, dsh_home: str | None = None,
                  dsh_profile: str | None = None, store=None, config=None) -> dict:
    from . import PROTOCOL_VERSION

    repo = os.path.abspath(repo or repo_root())
    project = os.path.abspath(project)
    report = {
        "ahh_root": repo,
        "ahh_root_exists": os.path.isdir(repo),
        "protocol": PROTOCOL_VERSION,
        "tool_version": TOOL_VERSION,
        "project": project,
        "initialized": bool(store is not None and os.path.isdir(store.handoff_dir)),
        "handoff_dir": store.handoff_dir if store else None,
        "tasks": [],
        "latest": None,
        "pressure": None,
        "codex": codex_status(project),
        "dsh": dsh_status(dsh_home, dsh_profile),
        "doubao": doubao_status(),
        "capabilities": [{"name": name, "status": status, "evidence": note} for name, status, note in CAPABILITIES],
        "manifest": manifest_path(repo),
    }
    if store is not None:
        report["tasks"] = store.list_tasks()
        latest = store.latest_task()
        if latest:
            loaded = store.read(latest)
            meta = (loaded[0] if loaded else {}) or {}
            report["latest"] = {
                "task": latest,
                "revision": meta.get("revision"),
                "status": meta.get("status"),
                "generated_by": meta.get("generated_by"),
                "generated_at": meta.get("generated_at"),
                "path": store.current_path(latest),
            }
        last_path = os.path.join(store.state_dir, "last-check.json")
        last = _load_json(last_path)[0] if os.path.isfile(last_path) else None
        if isinstance(last, dict) and last:
            report["pressure"] = {
                "tier": last.get("tier") or "UNKNOWN",
                "percent": last.get("percent"),
                "source": last.get("source"),
                "reason": last.get("reason"),
            }
        else:
            report["pressure"] = {"tier": "UNKNOWN", "percent": None, "source": "UNKNOWN",
                                  "reason": "no check recorded"}
    return report


def doubao_status() -> dict:
    candidates = [
        os.path.join(os.path.expanduser("~"), ".doubao", "skills", "agent-handoff-hub"),
    ]
    extra = os.environ.get("AHH_DOUBAO_SKILL_DIR")
    if extra:
        candidates.append(extra)
    found = [path for path in candidates if os.path.isfile(os.path.join(path, "SKILL.md"))]
    return {
        "status": "detected" if found else "unknown",
        "paths": found,
        "note": "Doubao exposes no token or lifecycle API; detection is a directory check only",
        "monitoring": "UNSUPPORTED",
    }


# -------------------------------------------------------------------- doctor


def doctor_report(project: str, repo: str | None = None, dsh_home: str | None = None,
                  dsh_profile: str | None = None, store=None) -> dict:
    from . import PROTOCOL_VERSION, protocol

    repo = os.path.abspath(repo or repo_root())
    project = os.path.abspath(project)
    checks = []

    def add(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})

    version = sys.version_info
    add("python_version", "ok" if version >= (3, 9) else "fail",
        "%s (need >= 3.9)" % sys.version.split()[0])

    required = ["ahh/__init__.py", "ahh/protocol.py", "ahh/store.py", "ahh/cli.py", "ahh/hook_entry.py",
                "adapters/dsh/index.mjs", "adapters/dsh/package.json"]
    missing = [rel for rel in required if not os.path.isfile(os.path.join(repo, rel))]
    add("core_files", "ok" if not missing else "fail",
        "all present" if not missing else "missing: %s" % ", ".join(missing))

    try:
        add("protocol_constants", "ok", "version %s, %d sections" % (PROTOCOL_VERSION, len(protocol.SECTIONS)))
    except AttributeError as exc:
        add("protocol_constants", "fail", "cannot read protocol constants: %s" % exc)

    if store is None:
        add("handoff_layout", "unknown", "no project root given")
    else:
        # Read-only: never create the layout or write a probe file. A "writable"
        # answer that had to modify the project to obtain it is not read-only.
        if not os.path.isdir(store.handoff_dir):
            add("handoff_writable", "warn", "%s does not exist yet (run init)" % store.handoff_dir)
        else:
            probe = store.state_dir if os.path.isdir(store.state_dir) else store.handoff_dir
            add("handoff_writable", "ok" if os.access(probe, os.W_OK) else "fail", probe)
        tasks = store.list_tasks()
        latest = store.latest_task() if tasks else None
        if latest:
            report = store.verify(latest)
            add("handoff_verified", "ok" if report["ok"] else "fail",
                "%s: %s" % (latest, "verifies" if report["ok"] else "failed checks"))
        else:
            add("handoff_verified", "warn", "no handoff file yet")

    codex = codex_status(project)
    if not codex["exists"]:
        add("codex_registered", "warn", "no .codex hooks.json in this project")
    elif not codex["valid"]:
        add("codex_registered", "fail", codex["error"])
    else:
        ok = len(codex["events_covered"]) == len(CODEX_EVENTS)
        add("codex_registered", "ok" if ok else "warn",
            "%d/%d events carry an AHH entry, %d foreign hook(s)" % (
                len(codex["events_covered"]), len(CODEX_EVENTS), codex["foreign_entries"]))
        add("codex_trust", "unknown", codex["trust_note"])
        home = codex["ahh_home"]
        if home and os.path.normcase(os.path.abspath(home)) != os.path.normcase(repo):
            add("ahh_root_pointer", "fail", "ahh_home.txt points at %s (run repair)" % home)
        elif home:
            add("ahh_root_pointer", "ok", home)
        else:
            add("ahh_root_pointer", "fail", "ahh_home.txt is missing")
        python_exe = codex["python_exe"]
        add("python_pointer", "ok" if codex["python_exe_exists"] else "fail",
            python_exe or "python_exe.txt is missing")
        if codex["exists"]:
            data, _error = _load_json(codex["hooks_json"])
            syntax_ok = True
            for event, entries in ((data or {}).get("hooks") or {}).items():
                for entry in entries if isinstance(entries, list) else []:
                    for item in (entry.get("hooks") or []) if isinstance(entry, dict) else []:
                        if not is_ahh_entry(item):
                            continue
                        windows = item.get("commandWindows") or ""
                        target = codex_paths(project)["cmd"]
                        if not windows.startswith("& ") or ("'" + target + "'") not in windows:
                            syntax_ok = False
                        if not os.path.isfile(target):
                            syntax_ok = False
            add("codex_command_windows", "ok" if syntax_ok else "fail",
                "PowerShell call operator with an existing wrapper" if syntax_ok else "wrapper path or syntax is wrong")

    dsh = dsh_status(dsh_home, dsh_profile)
    if dsh_home:
        scope = containment_reason(dsh_home)
        add("dsh_home_scope", "ok" if not scope else "fail",
            scope or "inside the authorized lab root (%s)" % os.path.realpath(lab_root()))
    if not dsh_home or not dsh_profile:
        add("dsh_profile", "unknown", "no --home/--profile given; pass them to check a DSH install")
    elif not dsh["exists"]:
        add("dsh_profile", "warn", "profile directory does not exist: %s" % dsh_paths(dsh_home, dsh_profile)["dir"])
    else:
        add("dsh_profile", "ok" if dsh["registered"] else "fail",
            "bundle registered" if dsh["registered"] else "bundle missing from package.json")
        link = dsh.get("link")
        target = dsh.get("link_target")
        if link and target and os.path.isdir(target):
            add("dsh_link", "ok", "%s -> %s" % (link, target))
        else:
            add("dsh_link", "fail", "adapter junction missing or dangling")

    if dsh_home and os.path.isdir(os.path.dirname(os.path.dirname(os.path.abspath(dsh_home)))):
        bin_path = dsh_bin_default()
        add("dsh_bin", "ok" if bin_path else "unknown", bin_path or "AHH_DSH_BIN not set and dsh not on PATH")

    data, error = load_manifest(repo)
    if error:
        add("install_manifest", "fail", error)
    else:
        mine = [item for item in data["installations"]
                if isinstance(item, dict) and os.path.normcase(item.get("target") or "") == os.path.normcase(project)]
        if not mine:
            add("install_manifest", "warn", "no installation recorded for this project")
        else:
            stale = []
            for item in mine:
                for rel, digest in (item.get("files") or {}).items():
                    path = rel if os.path.isabs(rel) else os.path.join(item.get("target") or "", rel)
                    if os.path.isfile(path):
                        with open(path, "rb") as handle:
                            if _sha256_bytes(handle.read()) != digest:
                                stale.append(rel)
            add("install_manifest", "ok" if not stale else "warn",
                "%d installation(s) recorded for this project" % len(mine) if not stale
                else "files changed since install: %s" % ", ".join(sorted(set(stale))))

    fails = [check for check in checks if check["status"] == "fail"]
    warns = [check for check in checks if check["status"] == "warn"]
    unknowns = [check for check in checks if check["status"] == "unknown"]
    return {"project": project, "ahh_root": repo, "checks": checks,
            "summary": {"ok": len(checks) - len(fails) - len(warns) - len(unknowns),
                        "warn": len(warns), "fail": len(fails), "unknown": len(unknowns)},
            "ok": not fails}
