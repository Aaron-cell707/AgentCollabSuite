"""Handoff storage: safe task paths, atomic publish, history, verification.

Write-safety contract
--------------------
1. Task ids are validated and the resolved directory must stay inside the
   handoff root; nothing is ever written outside it.
2. Publishing takes a cross-process lock, writes a temp file in the same
   directory, fsyncs, then ``os.replace``s it over CURRENT.md. A crash or an
   error leaves the previous CURRENT.md byte-for-byte intact.
3. The previous CURRENT.md is copied into ``history/`` before the replace, so the
   last valid version survives even if the process is killed mid-publish.
4. Two saves with identical content do not produce a new revision.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import secrets
import sys
import time

from . import PROTOCOL_VERSION, protocol
from .filelock import FileLock, LockTimeout
from .redact import redact_tree

DEFAULT_HANDOFF_DIR = ".handoff"

_TASK_ID_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9._\-\u4e00-\u9fff]{0,63}$")
_WIN_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {"lpt%d" % i for i in range(1, 10)}
_HISTORY_RE = re.compile(r"^\d{8}T\d{6}Z-r\d+\.md$")
_META_FENCE = "```ahh-meta"
_CONFIG_NAMES = ("ahh.config.json", "ahh.config.example.json")


class PathSafetyError(ValueError):
    pass


class IntegrityError(ValueError):
    """An existing CURRENT.md no longer matches the digest it was published with.

    Raised instead of treating such a file as a duplicate, and instead of overwriting
    it: rewriting would launder an edit that may be exactly what the user needs to see.
    """


def project_root(start: str) -> str:
    """Nearest ancestor holding ``.git`` or an AHH handoff directory.

    A hook process cannot rely on the working directory alone: a host may start
    in a subdirectory, and a desktop shell may not start there at all. Walking up
    is the only rule that keeps one project's handoff out of another's tree.
    """
    current = os.path.abspath(start)
    fallback = current
    while True:
        if os.path.isdir(os.path.join(current, ".git")) or os.path.isfile(os.path.join(current, ".git")):
            return current
        if os.path.isdir(os.path.join(current, DEFAULT_HANDOFF_DIR)):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            return fallback
        current = parent


def ahh_state_reason(root: str, handoff_name: str = DEFAULT_HANDOFF_DIR) -> tuple[bool, str]:
    """Is there *AHH* state under ``root``? Returns (present, reason).

    A same-named directory from another tool must never be mistaken for an AHH
    project, so a bare ``.handoff`` directory is not enough. Three markers are
    accepted, each one produced only by this package:

    * ``ahh.config.json`` / ``ahh.config.example.json`` in the handoff directory
      (``init`` writes the example, a user may write the real one);
    * a task directory whose ``CURRENT.md`` starts with the protocol fence
      `` ```ahh-meta `` (only ``Store.publish`` writes that block).

    Read-only on purpose: a monitoring entry point must not create the very
    directory it is inspecting.
    """
    handoff = os.path.join(os.path.abspath(root), handoff_name)
    if not os.path.isdir(handoff):
        return False, "no %s directory" % handoff_name
    for name in _CONFIG_NAMES:
        if os.path.isfile(os.path.join(handoff, name)):
            return True, "config:%s" % name
    try:
        names = sorted(os.listdir(handoff))
    except OSError:
        return False, "handoff directory is unreadable"
    for name in names:
        if name.startswith("."):
            continue
        try:
            validate_task_id(name)
        except PathSafetyError:
            continue
        current = os.path.join(handoff, name, "CURRENT.md")
        if not os.path.isfile(current):
            continue
        try:
            with open(current, "r", encoding="utf-8", errors="replace") as handle:
                head = handle.read(4096).lstrip()
        except OSError:
            continue
        if head.startswith(_META_FENCE) or ("\n" + _META_FENCE) in head or ("\r\n" + _META_FENCE) in head:
            return True, "task:%s" % name
    return False, "%s exists but holds no AHH marker (not created by AHH)" % handoff_name


def validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str):
        raise PathSafetyError("task id must be a string")
    task_id = task_id.strip()
    if not task_id:
        raise PathSafetyError("task id is empty")
    if task_id.lower() in _WIN_RESERVED:
        raise PathSafetyError("task id %r is a reserved Windows device name" % task_id)
    if not _TASK_ID_RE.match(task_id):
        raise PathSafetyError(
            "task id %r is invalid: use letters, digits, CJK, dot, dash or underscore (no separators, no leading dot)" % task_id
        )
    if ".." in task_id:
        raise PathSafetyError("task id must not contain '..'")
    return task_id


def _inside(base: str, candidate: str) -> bool:
    base_real = os.path.normcase(os.path.realpath(base))
    cand_real = os.path.normcase(os.path.realpath(candidate))
    if cand_real == base_real:
        return True
    return os.path.commonpath([base_real, cand_real]) == base_real


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _atomic_write(path: str, text: str) -> None:
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    tmp = os.path.join(directory, ".%s.tmp-%d-%s" % (os.path.basename(path), os.getpid(), secrets.token_hex(4)))
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class Store:
    def __init__(self, root: str, config):
        if not root:
            raise ValueError("root is required")
        self.root = os.path.abspath(root)
        self.config = config
        self.handoff_dir = os.path.join(self.root, config.handoff_root_name)
        self.state_dir = os.path.join(self.handoff_dir, ".state")

    # --- layout -----------------------------------------------------
    def ensure_layout(self) -> None:
        os.makedirs(self.handoff_dir, exist_ok=True)
        os.makedirs(self.state_dir, exist_ok=True)

    def task_dir(self, task_id: str) -> str:
        task_id = validate_task_id(task_id)
        path = os.path.join(self.handoff_dir, task_id)
        if not _inside(self.handoff_dir, path):
            raise PathSafetyError("task directory escapes the handoff root: %s" % path)
        return path

    def current_path(self, task_id: str) -> str:
        return os.path.join(self.task_dir(task_id), "CURRENT.md")

    def history_dir(self, task_id: str) -> str:
        return os.path.join(self.task_dir(task_id), "history")

    def list_tasks(self) -> list[str]:
        if not os.path.isdir(self.handoff_dir):
            return []
        tasks = []
        for name in sorted(os.listdir(self.handoff_dir)):
            if name.startswith("."):
                continue
            try:
                validate_task_id(name)
            except PathSafetyError:
                continue
            if os.path.isfile(os.path.join(self.handoff_dir, name, "CURRENT.md")):
                tasks.append(name)
        return tasks

    def latest_task(self) -> str | None:
        """The task published most recently, by CURRENT.md mtime then revision.

        Directory order is alphabetical, which would hand a host a stale handoff
        (``doubao-r4a`` before ``doubao-r4b``) whenever a project keeps more than
        one task. Ordering by the file that actually changed last is the only
        signal that does not depend on naming luck.
        """
        newest = None
        newest_key = None
        for task in self.list_tasks():
            try:
                mtime = os.path.getmtime(self.current_path(task))
            except OSError:
                continue
            revision = 0
            try:
                loaded = self.read(task)
                if loaded:
                    revision = int((loaded[0] or {}).get("revision") or 0)
            except (OSError, ValueError, TypeError):
                revision = 0
            key = (mtime, revision, task)
            if newest_key is None or key > newest_key:
                newest = task
                newest_key = key
        return newest

    # --- read -------------------------------------------------------
    def read(self, task_id: str):
        path = self.current_path(task_id)
        if not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        return protocol.parse(text)

    # --- file hashes ------------------------------------------------
    def file_entries(self, paths: list[str]) -> list[dict]:
        entries = []
        for raw in paths:
            rel = str(raw).replace("\\", "/").strip()
            if not rel:
                continue
            if os.path.isabs(rel) or rel.startswith("~"):
                raise PathSafetyError("changed_files entries must be relative to the project root: %r" % raw)
            if ".." in rel.split("/"):
                raise PathSafetyError("changed_files entries must not escape the project root: %r" % raw)
            absolute = os.path.join(self.root, rel)
            if not _inside(self.root, absolute):
                raise PathSafetyError("changed_files entry escapes the project root: %r" % raw)
            entry = {"path": rel.replace(os.sep, "/")}
            if os.path.isfile(absolute):
                entry["exists"] = True
                entry["size"] = os.path.getsize(absolute)
                entry["sha256"] = sha256_file(absolute)
            else:
                entry["exists"] = False
                entry["sha256"] = None
                entry["size"] = None
            entries.append(entry)
        return entries

    # --- publish ----------------------------------------------------
    def publish(self, draft: dict, *, generated_by: str = "manual", session: str | None = None, dry_run: bool = False) -> dict:
        doc = protocol.normalize_draft(draft)
        task_id = doc["task_id"]
        task_dir = self.task_dir(task_id)
        current = os.path.join(task_dir, "CURRENT.md")

        if self.config.data.get("redaction", {}).get("enabled", True):
            doc, hits = redact_tree(doc)
        else:
            hits = []
        if session:
            doc["session"] = session

        files = self.file_entries(doc["changed_files"])
        signature = protocol.content_signature(doc, files)

        os.makedirs(task_dir, exist_ok=True)
        lock = FileLock(os.path.join(task_dir, ".lock"), timeout=8.0)
        existing_meta, existing_sections, existing_text = {}, {}, None
        try:
            with lock:
                if os.path.isfile(current):
                    try:
                        with open(current, "r", encoding="utf-8") as handle:
                            existing_text = handle.read()
                    except UnicodeDecodeError as exc:
                        raise IntegrityError(
                            "%s is not valid UTF-8 (%s); refusing to overwrite it" % (current, exc)
                        )
                    existing_meta, existing_sections, _ = protocol.parse(existing_text)
                if existing_text:
                    # Checked before the duplicate branch on purpose: a handoff someone
                    # edited must never be mistaken for "identical content", and must
                    # never be replaced by a fresh revision that carries a matching hash.
                    problem = self.integrity_problem(existing_meta, existing_text)
                    if problem:
                        raise IntegrityError(problem)
                if existing_meta.get("content_signature") == signature and not dry_run:
                    return {
                        "action": "duplicate",
                        "task_id": task_id,
                        "path": current,
                        "revision": existing_meta.get("revision"),
                        "message": "no new information: identical to the last published handoff",
                    }

                revision = int(existing_meta.get("revision") or 0) + 1
                meta = {
                    "protocol": PROTOCOL_VERSION,
                    "task_id": task_id,
                    "title": doc["title"],
                    "status": doc["status"],
                    "generated_at": _now(),
                    "generated_by": doc.get("generated_by") or generated_by,
                    "host": {"os": platform.system(), "python": sys.version.split()[0]},
                    "session": doc.get("session"),
                    "model": doc.get("model"),
                    "context": doc.get("context"),
                    "files": files,
                    "content_signature": signature,
                    "revision": revision,
                    "redactions": len(hits),
                    "prev": None,
                }
                if dry_run:
                    preview = protocol.render(doc, meta)
                    meta[protocol.BODY_HASH_FIELD] = protocol.content_digest(meta, preview)
                    return {"action": "dry-run", "task_id": task_id, "path": current,
                            "text": protocol.render(doc, meta), "revision": revision}

                if existing_text:
                    history_name = self._history_name(existing_meta, revision - 1)
                    history_path = os.path.join(self.history_dir(task_id), history_name)
                    _atomic_write(history_path, existing_text)
                    meta["prev"] = "history/" + history_name
                    self._prune_history(task_id)

                # The digest is written last, once every other field (prev included) is
                # final, so it describes exactly what lands on disk. Rendering once
                # without it is what keeps the field from having to hash its own value.
                preview = protocol.render(doc, meta)
                meta[protocol.BODY_HASH_FIELD] = protocol.content_digest(meta, preview)
                _atomic_write(current, protocol.render(doc, meta))
                return {
                    "action": "written",
                    "task_id": task_id,
                    "path": current,
                    "revision": revision,
                    "redactions": len(hits),
                    "status": doc["status"],
                }
        except LockTimeout as exc:
            raise LockTimeout(str(exc))

    def _history_name(self, previous_meta: dict, previous_revision: int) -> str:
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        revision = previous_meta.get("revision") or previous_revision or 0
        return "%s-r%s.md" % (stamp, revision)

    def _prune_history(self, task_id: str) -> None:
        keep = int(self.config.keep_history)
        if keep <= 0:
            return
        directory = self.history_dir(task_id)
        if not os.path.isdir(directory):
            return
        names = [name for name in os.listdir(directory) if _HISTORY_RE.match(name)]
        if len(names) <= keep:
            return
        names.sort()
        for name in names[: len(names) - keep]:
            path = os.path.join(directory, name)
            if not _inside(directory, path):
                continue
            try:
                os.unlink(path)
            except OSError:
                pass

    # --- integrity ---------------------------------------------------
    @staticmethod
    def integrity_problem(meta: dict, text: str) -> str | None:
        """Why this existing file fails its own digest, or ``None`` when it is fine.

        A handoff without ``body_hash`` is a legacy file: nothing to compare, nothing
        to upgrade behind the user's back, so it passes here and reports "unverified"
        in ``verify`` instead.
        """
        if protocol.BODY_HASH_FIELD not in meta:
            return None
        recorded = meta.get(protocol.BODY_HASH_FIELD)
        if not isinstance(recorded, str) or not protocol.SHA256_HEX_RE.match(recorded):
            return "existing CURRENT.md has a malformed body_hash; refusing to treat it as a duplicate"
        if protocol.content_digest(meta, text) != recorded:
            return (
                "existing CURRENT.md does not match its body_hash (body or metadata changed after publish); "
                "refusing to treat it as a duplicate or to overwrite it"
            )
        return None

    @staticmethod
    def integrity_report(meta: dict, text: str) -> tuple[str, dict]:
        """Public, side-effect-free view of :meth:`_check_integrity`.

        Readers that hold their own text snapshot — an exported history revision, for
        instance — need the same digest verdict ``verify`` uses without re-reading
        ``CURRENT.md``. One implementation, two callers, so they cannot drift apart.
        """
        return Store._check_integrity(meta, text)

    @staticmethod
    def _check_integrity(meta: dict, text: str) -> tuple[str, dict]:
        """Return (state, check) where state is verified / failed / unverified."""
        if not meta:
            return "failed", {
                "name": "body",
                "ok": False,
                "detail": "no readable ahh-meta block: body_hash cannot be evaluated",
            }
        if protocol.BODY_HASH_FIELD not in meta:
            return "unverified", {
                "name": "body",
                "ok": True,
                "unverified": True,
                "detail": "legacy handoff: no body_hash (integrity NOT verified)",
            }
        recorded = meta.get(protocol.BODY_HASH_FIELD)
        if not isinstance(recorded, str) or not protocol.SHA256_HEX_RE.match(recorded):
            return "failed", {
                "name": "body",
                "ok": False,
                "detail": "body_hash is malformed (want 64 lowercase hex chars, got %r)" % (recorded,),
            }
        actual = protocol.content_digest(meta, text)
        if actual != recorded:
            return "failed", {
                "name": "body",
                "ok": False,
                "detail": "CURRENT.md changed after publish: body_hash mismatch (recorded %s, now %s)"
                          % (recorded[:16], actual[:16]),
            }
        return "verified", {
            "name": "body",
            "ok": True,
            "detail": "body_hash matches (body and metadata unchanged since publish)",
        }

    def integrity_state(self, task_id: str) -> dict:
        """Integrity verdict only, without the file / evidence checks.

        A host hook runs on a session-start budget, so this hashes one small text file
        and nothing else. It reuses ``_check_integrity`` rather than re-deriving the
        digest in an adapter.
        """
        try:
            loaded = self.read(task_id)
        except UnicodeDecodeError:
            return {"state": "failed", "detail": "CURRENT.md is not valid UTF-8"}
        if loaded is None:
            return {"state": "missing", "detail": "CURRENT.md not found"}
        state, check = self._check_integrity(loaded[0], loaded[2])
        return {"state": state, "detail": check["detail"]}

    # --- verification ------------------------------------------------
    def verify(self, task_id: str) -> dict:
        try:
            loaded = self.read(task_id)
        except UnicodeDecodeError as exc:
            return {
                "task_id": task_id,
                "ok": False,
                "recorded_status": None,
                "checks": [{"name": "structure", "ok": False,
                            "detail": "CURRENT.md is not valid UTF-8 (%s); integrity cannot be evaluated" % exc}],
                "failed": 1,
                "integrity": "failed",
            }
        if loaded is None:
            # Same shape as the normal report: callers must not have to guess
            # whether a missing handoff also carries "failed" / "recorded_status".
            return {
                "task_id": task_id,
                "ok": False,
                "recorded_status": None,
                "checks": [{"name": "current_exists", "ok": False, "detail": "CURRENT.md not found"}],
                "failed": 1,
                "integrity": "missing",
            }
        meta, sections, text = loaded
        checks: list[dict] = []
        for failure in protocol.required_failures(meta):
            checks.append({"name": "structure", "ok": False, "detail": failure})
        if not checks:
            checks.append({"name": "structure", "ok": True, "detail": "protocol/status/meta present"})

        integrity, body_check = self._check_integrity(meta, text)
        checks.append(body_check)

        recorded_status = meta.get("status")
        for entry in meta.get("files") or []:
            path = os.path.join(self.root, entry.get("path", ""))
            exists = os.path.isfile(path) and _inside(self.root, path)
            if not exists:
                checks.append({"name": "file", "ok": False, "detail": "%s is missing on disk" % entry.get("path")})
                continue
            live = sha256_file(path)
            if entry.get("sha256") and live != entry["sha256"]:
                checks.append(
                    {
                        "name": "file",
                        "ok": False,
                        "detail": "%s changed since the handoff (recorded %s, now %s)" % (
                            entry.get("path"),
                            str(entry.get("sha256"))[:16],
                            live[:16],
                        ),
                    }
                )
            else:
                checks.append({"name": "file", "ok": True, "detail": "%s hash matches" % entry.get("path")})

        for bullet in sections.get("evidence") or []:
            if bullet.startswith("- (none)"):
                continue
            ref = None
            match = re.search(r"(?:\(file\)|\(test\)|\(command\))\s*:\s*(.*?)(?:\s*→|$)", bullet)
            if match:
                ref = match.group(1).strip()
            if ref and not ref.startswith("[REDACTED"):
                absolute = os.path.join(self.root, ref)
                if os.path.isabs(ref) or os.path.exists(absolute):
                    checks.append({"name": "evidence", "ok": True, "detail": "evidence reference resolves: %s" % ref})
                elif re.match(r"^\w[\w.-]*\s+", ref) or " " in ref:
                    checks.append({"name": "evidence", "ok": True, "detail": "command evidence requires a re-run: %s" % ref})
                else:
                    checks.append({"name": "evidence", "ok": False, "detail": "evidence path not found: %s" % ref})

        failed = [check for check in checks if not check["ok"]]
        if recorded_status == "PASS" and failed:
            checks.append(
                {
                    "name": "status",
                    "ok": False,
                    "detail": "recorded status PASS is not reproduced by independent checks; treat as UNVERIFIED",
                }
            )
        failed = [check for check in checks if not check["ok"]]
        return {
            "task_id": task_id,
            "ok": not failed,
            "recorded_status": recorded_status,
            "checks": checks,
            "failed": len(failed),
            "integrity": integrity,
        }
