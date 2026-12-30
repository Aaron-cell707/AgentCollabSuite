"""Read-only portability audit for an AHH checkout.

What it answers, without writing anything:

* A — which files locate themselves relative to the checkout (so they move with it);
* B — which external project paths were chosen by the user (they do not move);
* C — which absolute bindings were written into host installs (they need a rebind);
* D — which interpreter is required (the checkout never bundles one).

Run:

    python scripts/portability_audit.py
    python scripts/portability_audit.py --ahh-home "E:\\AI\\便携 副本" --json

Exit code 0 = every binding points at this checkout; 1 = at least one stale or
missing binding (see the printed minimal repair hints). It never repairs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

ENTRY_FILES = {
    "ahh.cmd": "uses %~dp0 (directory of the script)",
    "ahh_ui.cmd": "uses %~dp0 (directory of the script)",
    "ahh_launcher.py": "uses __file__ and AHH_HOME",
    "ahh_ui.py": "uses __file__",
}


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        return ""


def same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def default_doubao_skill() -> str:
    base = os.environ.get("LOCALAPPDATA") or ""
    if not base:
        return ""
    return os.path.join(base, "Doubao", "User Data", "Default", ".doubao",
                        "agent_mode", "workspace", ".user_skills",
                        "agent-handoff-hub", "SKILL.md")


def entry_checks(repo: str) -> list[dict]:
    rows = []
    for name, note in ENTRY_FILES.items():
        rows.append({"check": name, "ok": os.path.isfile(os.path.join(repo, name)), "detail": note})
    for name in ("ahh", "skills/agent-handoff-hub/SKILL.md", "PROTOCOL.md"):
        path = os.path.join(repo, *name.split("/"))
        rows.append({"check": name, "ok": os.path.exists(path), "detail": "required for a complete checkout"})
    state = os.path.join(repo, ".ahh")
    rows.append({"check": ".ahh/", "ok": os.path.isdir(state),
                 "detail": "recent projects / install ledger; gitignored, travels with the root"})
    return rows


def load_ledger(repo: str) -> list[dict]:
    path = os.path.join(repo, ".ahh", "installs.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    entries = data.get("installations") if isinstance(data, dict) else None
    return [item for item in entries if isinstance(item, dict)] if isinstance(entries, list) else []


def audit_installation(entry: dict, repo: str) -> dict:
    target = str(entry.get("target") or "")
    recorded_root = str(entry.get("ahh_root") or "")
    recorded = (entry.get("files") or {})
    keys = [str(name).replace("/", "\\").lower() for name in recorded]
    # User scope is flat (hooks.json beside ahh_home.txt); project scope lives in
    # <project>\.codex\. The recorded file names are the only honest signal.
    user_scope = any(name == "hooks.json" or name.startswith("ahh-") for name in keys)
    base = target if user_scope else os.path.join(target, ".codex")
    pointer = os.path.join(base, "ahh_home.txt")
    home = read_text(pointer).strip()
    python_file = os.path.join(base, "python_exe.txt")
    python_exe = read_text(python_file).strip()
    missing, changed = [], []
    for relative, digest in recorded.items():
        path = os.path.join(target, str(relative).replace("\\", os.sep))
        if not os.path.isfile(path):
            missing.append(relative)
            continue
        try:
            if sha256_file(path).lower() != str(digest).lower():
                changed.append(relative)
        except OSError:
            missing.append(relative)

    if not os.path.isdir(target):
        status = "TARGET-GONE"
    elif not user_scope and not os.path.isfile(os.path.join(base, "hooks.json")):
        status = "NOT-INSTALLED"
    elif not os.path.isfile(pointer) and not os.path.isfile(os.path.join(base, "ahh-hook.cmd")):
        # The wrapper and the pointer are both gone: this integration was removed,
        # it is not a moved checkout waiting for a rebind.
        status = "NOT-INSTALLED"
    elif not home:
        status = "NO-POINTER"
    elif not same_path(home, repo):
        status = "STALE-ROOT"
    elif missing:
        status = "FILES-MISSING"
    elif changed:
        status = "FILES-CHANGED"
    else:
        status = "BOUND"

    return {
        "id": entry.get("id"),
        "scope": "user" if user_scope else "project",
        "target": target,
        "recorded_root": recorded_root,
        "pointer": pointer,
        "pointer_value": home,
        "python_exe": python_exe,
        "python_exists": bool(python_exe) and os.path.isfile(python_exe),
        "missing": missing,
        "changed": changed,
        "status": status,
    }


def doubao_check(path: str, repo: str) -> dict:
    if not path:
        return {"path": "", "status": "SKIPPED"}
    if not os.path.isfile(path):
        return {"path": path, "status": "MISSING"}
    try:
        digest = sha256_file(path)
    except OSError:
        return {"path": path, "status": "UNREADABLE"}
    text = read_text(path).replace("/", "\\").lower()
    expected = os.path.join(repo, "ahh.cmd").replace("/", "\\").lower()
    return {
        "path": path,
        "status": "BOUND" if expected in text else "STALE-TEXT",
        "sha256": digest,
        "bytes": os.path.getsize(path),
    }


def check_text(root: str, doubao_skill: str = "", as_json: bool = False) -> str:
    repo = os.path.abspath(root)
    ledger = load_ledger(repo)
    installations = [audit_installation(entry, repo) for entry in ledger]
    doubao = doubao_check(doubao_skill or default_doubao_skill(), repo)

    problems = [item for item in installations
                if item["status"] in ("NO-POINTER", "STALE-ROOT", "FILES-MISSING", "FILES-CHANGED")]
    if doubao["status"] in ("STALE-TEXT", "MISSING", "UNREADABLE"):
        problems.append({"id": "doubao-skill", "status": doubao["status"]})

    payload = {"ahh_root": repo, "entries": entry_checks(repo), "installations": installations,
               "doubao": doubao, "problems": len(problems)}
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0 if not problems else 1

    print("AHH portability audit (read-only)")
    print("AHH root: %s" % repo)
    print("")
    print("[A] root-relative entry points (these move with the checkout)")
    for row in payload["entries"]:
        print("  %-6s %s  — %s" % ("OK" if row["ok"] else "MISS", row["check"], row["detail"]))
    print("")
    print("[B] external project roots (chosen by the user; NOT moved by AHH)")
    recent = read_recent(repo)
    if recent:
        for item in recent:
            print("  %s  %s" % ("exists" if os.path.isdir(item) else "missing", item))
    else:
        print("  (none recorded)")
    print("")
    print("[C] host-written absolute bindings (need a rebind after a move)")
    if not installations:
        print("  (no Codex installation recorded in .ahh/installs.json)")
    for item in installations:
        print("  %-12s %s  (%s scope)" % (item["status"], item["target"], item["scope"]))
        print("               ahh_home.txt -> %s" % (item["pointer_value"] or "(missing)"))
        if item["status"] == "STALE-ROOT":
            print("               minimal fix: run install again for this scope (hooks stay as they are)")
        if item["missing"]:
            print("               missing: %s" % ", ".join(item["missing"]))
        if item["changed"]:
            print("               changed since install: %s" % ", ".join(item["changed"]))
    print("  %-12s %s" % (doubao["status"], doubao["path"] or "(no Doubao skill found)"))
    if doubao["status"] == "STALE-TEXT":
        print("               minimal fix: re-import the skill from %s (do not edit the installed copy by hand)"
              % os.path.join(repo, "skills", "agent-handoff-hub"))
    print("")
    print("[D] Python runtime (never bundled)")
    print("  interpreter: %s" % sys.executable)
    print("  version: %s" % sys.version.split()[0])
    try:
        import tkinter  # noqa: F401

        print("  tkinter: available (the window can start)")
    except Exception:  # noqa: BLE001
        print("  tkinter: MISSING — ahh_ui.cmd will refuse to start until Python is repaired")
    print("")
    if problems:
        print("verdict: %d binding(s) need attention (see the minimal fix lines above)" % len(problems))
        return 1
    print("verdict: all recorded bindings point at this checkout")
    return 0


def read_recent(repo: str) -> list[str]:
    path = os.path.join(repo, ".ahh", "ui-recent.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError, UnicodeDecodeError):
        return []
    items = data.get("projects") if isinstance(data, dict) else None
    return [item for item in items if isinstance(item, str)] if isinstance(items, list) else []


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only AHH portability audit")
    parser.add_argument("--ahh-home", default=ROOT)
    parser.add_argument("--doubao-skill", default="")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not os.path.isdir(args.ahh_home):
        print("not a directory: %s" % args.ahh_home, file=sys.stderr)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 - older consoles
        pass
    return check_text(args.ahh_home, args.doubao_skill, args.json)


if __name__ == "__main__":
    raise SystemExit(main())
