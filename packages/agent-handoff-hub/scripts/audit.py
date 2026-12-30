"""Static audit: no network, no child processes, no dynamic execution, no recursive deletes.

Run: python scripts/audit.py
Exit code 0 = clean, 1 = findings that need review.
"""

from __future__ import annotations

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

TARGETS = [
    ("ahh", ".py"),
    ("adapters/dsh", ".mjs"),
]

# Single-file entry points that live outside those directories. They are the
# code an agent in another project runs first, so the audit must see them.
ROOT_FILES = [
    "ahh_launcher.py",
    "ahh_ui.py",
]

CHECKS = [
    ("network", re.compile(r"(?i)\b(?:import\s+requests|import\s+urllib|from\s+urllib|import\s+http\.client|import\s+socket|import\s+ftplib|fetch\s*\(|https?://\s*\+)")),
    ("child_process", re.compile(r"(?i)\b(?:subprocess|os\.system|os\.popen|Popen\s*\(|execv|spawnSync|child_process)\b")),
    ("dynamic_exec", re.compile(r"(?i)\beval\s*\(|\bexec\s*\(")),
    ("recursive_delete", re.compile(r"shutil\.rmtree|rm\s+-rf|Remove-Item\s+-Recurse")),
    ("hardcoded_user_path", re.compile(r"C:\\Users\\")),
    ("host_config_write", re.compile(r"(?i)(\.codex[\\/]+hooks\.json|\.dsh[\\/]+profiles)")),
]

# (file suffix, check name) pairs that are reviewed and acceptable.
# Every entry prints as a "reviewed exception" line in the audit output, so an
# exception can never be silent. Adding one is a scope decision, not a fix.
ALLOW = {
    ("ahh/store.py", "recursive_delete"): "no rmtree; only os.unlink of self-created temp/history files",
    ("ahh/install.py", "child_process"): (
        "R5 installer runs the host's own tooling only: node for a directory junction "
        "and `dsh --dump-config`. No host session, no model, no user-level config."
    ),
    ("ahh/sessions.py", "child_process"): (
        "R8-C1 read-only session list: spawns the official `codex app-server --listen stdio://` "
        "and sends initialize + thread/list only. No turn/start, no queue, no resume, no host files."
    ),
}


def iter_files():
    for name in ROOT_FILES:
        path = os.path.join(ROOT, name)
        if os.path.isfile(path):
            yield path
    for relative, suffix in TARGETS:
        base = os.path.join(ROOT, relative)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [name for name in dirnames if name not in {"__pycache__", "test", "tests", "node_modules"}]
            for name in filenames:
                if name.endswith(suffix):
                    yield os.path.join(dirpath, name)


def scan():
    findings = []
    reviewed = []
    for path in iter_files():
        rel = os.path.relpath(path, ROOT).replace("\\", "/")
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                for name, pattern in CHECKS:
                    if not pattern.search(line):
                        continue
                    entry = {"file": rel, "line": number, "check": name, "text": line.strip()[:140]}
                    if (rel, name) in ALLOW:
                        reviewed.append(entry)
                    else:
                        findings.append(entry)
    return findings, reviewed


def main() -> int:
    findings, reviewed = scan()
    print("files scanned: %d" % len(list(iter_files())))
    if reviewed:
        print("\nreviewed exceptions:")
        for entry in reviewed:
            print("  %s:%s [%s] %s" % (entry["file"], entry["line"], entry["check"], entry["text"]))
    if findings:
        print("\nFINDINGS:")
        for entry in findings:
            print("  %s:%s [%s] %s" % (entry["file"], entry["line"], entry["check"], entry["text"]))
        return 1
    print("\naudit: clean — no network calls, no child processes, no dynamic execution, no recursive deletes, no host config writes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
