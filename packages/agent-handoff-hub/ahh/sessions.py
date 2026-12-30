"""Read-only Codex session enumeration for the handoff UI.

Why this exists
---------------
R8-A verified on this machine that ``codex app-server`` answers ``thread/list``
with real thread metadata (id, cwd, name, status, updatedAt). R8-C1 needs that
list to let a person pick a *source* or *target* conversation, but nothing here
may start a turn, resume a thread, or touch Codex's SQLite files.

What this deliberately does NOT do
----------------------------------
* No ``turn/start``, no ``queue``, no ``thread/resume``; the only methods sent are
  ``initialize``, ``initialized`` and ``thread/list`` (plus ``thread/read`` when
  ``include_metadata`` is asked for, always with ``includeTurns=false``).
* No conversation text: rows carry titles and timestamps only.
* No persistence: the list lives in memory for one window; closing the window
  ends the child process (the caller owns ``CodexSessions`` as a context manager).
* No identity claim: ``cwd``/``name`` are metadata, not authentication.

The child process is the official CLI, so this is the one reviewed
child-process exception outside the installer (see ``scripts/audit.py``).
"""

from __future__ import annotations

import json
import os
import queue
import shutil
import subprocess
import threading
import time

DEFAULT_LIMIT = 30
DEFAULT_TIMEOUT = 25.0

# Capability words used by the UI. Keep them short and strictly truthful.
CAP_READ = "元数据可读"
CAP_RESUME = "可恢复（thread/resume 接口存在，未实测）"
CAP_DIRECT = "可直接投递：本阶段未启用"
CAP_MANUAL = "仅手动交接"


class SessionError(Exception):
    """Any refusal or failure that the UI should show as text, not a traceback."""


class SessionUnavailable(SessionError):
    """No Codex CLI, or the app server could not be started."""


class SessionTimeout(SessionError):
    """The app server did not answer in time; the call is abandoned, not retried blind."""


def normalize_root(path: str | None) -> str:
    """Compare project roots the way Windows does: case-insensitive, no trailing separator."""
    value = str(path or "").strip().replace("/", "\\")
    return value.rstrip("\\").lower()


def same_project(left: str | None, right: str | None) -> bool:
    return bool(normalize_root(left)) and normalize_root(left) == normalize_root(right)


def find_codex_exe() -> str:
    """Locate the official CLI without hardcoding a user path.

    Order: ``AHH_CODEX_EXE`` (explicit override) → the Codex desktop install
    (``%LOCALAPPDATA%\\OpenAI\\Codex\\bin\\*\\codex.exe``, newest build) → ``codex``
    on PATH. Returns ``""`` when nothing is found.
    """
    override = os.environ.get("AHH_CODEX_EXE", "").strip()
    if override and os.path.isfile(override):
        return override
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        bin_root = os.path.join(local, "OpenAI", "Codex", "bin")
        candidates = []
        if os.path.isdir(bin_root):
            for name in os.listdir(bin_root):
                exe = os.path.join(bin_root, name, "codex.exe")
                if os.path.isfile(exe):
                    candidates.append((os.path.getmtime(exe), exe))
        if candidates:
            return sorted(candidates)[-1][1]
    return shutil.which("codex") or ""


def _row(item: dict) -> dict:
    status = item.get("status")
    if isinstance(status, dict):
        status_text = str(status.get("type") or "")
        flags = status.get("activeFlags") or []
    else:
        status_text = str(status or "")
        flags = []
    accepted = item.get("canAcceptDirectInput")
    return {
        "id": str(item.get("id") or ""),
        "session_id": str(item.get("sessionId") or item.get("id") or ""),
        "title": str(item.get("name") or "").strip(),
        "cwd": str(item.get("cwd") or ""),
        "updated_at": str(item.get("updatedAt") or item.get("recencyAt") or ""),
        "status": status_text,
        "active_flags": [str(flag) for flag in flags if flag],
        "loaded": status_text not in ("notLoaded", ""),
        # Raw tri-state: None means the server did not answer the capability.
        "direct_input": accepted if isinstance(accepted, bool) else None,
        "can_accept_direct_input": bool(accepted) if accepted is not None else False,
        "ephemeral": bool(item.get("ephemeral")),
        "source": str(item.get("source") or item.get("threadSource") or ""),
    }


def filter_rows(items: list[dict], project_root: str) -> list[dict]:
    """Keep only rows whose ``cwd`` is exactly this project.

    The server-side ``cwd`` filter is not treated as sufficient: R8-A saw it
    normalise case, so every returned row is re-checked here before it can appear
    as a candidate. A session from another project is never offered silently.
    """
    wanted = normalize_root(project_root)
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = _row(item)
        if not row["id"] or not row["cwd"]:
            continue
        if normalize_root(row["cwd"]) != wanted:
            continue
        rows.append(row)
    return rows


def sort_rows(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: row["updated_at"], reverse=True)


def capabilities(row: dict | None) -> dict:
    """What can be said about one thread *without* claiming delivery."""
    if not row:
        return {
            "readable": False,
            "resumable": False,
            "direct": False,
            "loaded": False,
            "summary": CAP_MANUAL,
            "note": "未选择会话：只能手动交接（复制指令或导出 Markdown）。",
        }
    loaded = bool(row.get("loaded"))
    direct = bool(row.get("can_accept_direct_input")) and loaded
    return {
        "readable": True,
        "resumable": True,
        "direct": direct,
        "loaded": loaded,
        "summary": "%s · %s · %s%s" % (
            CAP_READ, CAP_RESUME, CAP_DIRECT,
            "" if loaded else " · 状态 notLoaded（不能当作可发送）",
        ),
        "note": (
            "该会话在当前 app-server 中可接收输入（本阶段仍不发送）。"
            if direct else
            "会话未加载或不可接收输入：本阶段只选择、不发送；如需交接请手动复制指令。"
        ),
    }


def _time_text(value: str) -> str:
    """The CLI returns epoch seconds on this machine; older probes saw ISO strings."""
    text = str(value or "").strip()
    if not text:
        return ""
    if text.isdigit():
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(text)))
        except (OSError, OverflowError, ValueError):
            return text
    return text.replace("T", " ")[:16]


def short_id(row: dict, length: int = 8) -> str:
    """The leading characters of a thread id, for a list where the full id never fits."""
    value = str(row.get("id") or row.get("session_id") or "")
    return value[:length] if len(value) > length else value


def describe_row(row: dict) -> str:
    parts = [row.get("id", "")]
    if row.get("title"):
        parts.insert(0, row["title"])
    if row.get("updated_at"):
        parts.append("更新 %s" % _time_text(row["updated_at"])
                     if _time_text(row["updated_at"]) else "更新时间未知")
    if row.get("status"):
        parts.append("状态 %s" % row["status"])
    return " · ".join(part for part in parts if part)


def display_value(row: dict) -> str:
    """Combobox text: readable enough to tell sessions apart, exact enough to resolve.

    A bare UUID list is unreadable and an empty title makes several rows look
    identical, so the value carries a short id plus the real last-activity time
    whenever the read-only metadata provides them. The full id is still accepted
    as input (``_resolve_session`` matches ``session_id`` first), so this is a
    display change only and never a lookup requirement.
    """
    title = (row.get("title") or "").strip() or "(未命名)"
    label = short_id(row)
    if not label:
        return title
    when = _time_text(row.get("updated_at"))
    if when:
        return "%s — %s · %s" % (title, label, when)
    return "%s — %s" % (title, label)


class CodexSessions:
    """One short-lived app-server child process, JSON-RPC over stdio.

    The caller must use it as a context manager; ``close()`` terminates the child
    so closing the window cannot leave a service behind.
    """

    def __init__(self, exe: str | None = None, *, command: list[str] | None = None,
                 timeout: float = DEFAULT_TIMEOUT, no_window: bool = False):
        self.exe = exe or find_codex_exe()
        self.timeout = timeout
        self._command = command
        self._no_window = bool(no_window)
        self._proc = None
        self._lines: queue.Queue = queue.Queue()
        self._next_id = 0
        self._stderr_tail: list[str] = []
        self.version = ""

    # -- lifecycle -----------------------------------------------------
    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.close()
        return False

    def start(self) -> None:
        if self._proc is not None:
            return
        if not self._command and not self.exe:
            raise SessionUnavailable("找不到 Codex CLI（可用 AHH_CODEX_EXE 指定，或安装 Codex 桌面版）")
        command = self._command or [self.exe, "app-server", "--listen", "stdio://"]
        extra: dict = {}
        if self._no_window and os.name == "nt":
            # A GUI process has no console, so Windows gives every console child
            # a new console window (the flash). CREATE_NO_WINDOW is the platform
            # way to say "no console" while stdio pipes keep working unchanged.
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if flags:
                extra["creationflags"] = flags
        try:
            self._proc = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, encoding="utf-8", bufsize=1,
                **extra
            )
        except OSError as exc:
            raise SessionUnavailable("无法启动 Codex app-server：%s" % exc)
        threading.Thread(target=self._read_stdout, name="ahh-sessions-stdout", daemon=True).start()
        threading.Thread(target=self._read_stderr, name="ahh-sessions-stderr", daemon=True).start()
        self._request("initialize", {"clientInfo": {"name": "ahh-ui", "version": "r8c1"}})
        self._notify("initialized", {})

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream and not stream.closed:
                    stream.close()
            except Exception:
                pass

    # -- transport -----------------------------------------------------
    def _read_stdout(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            self._lines.put(line)

    def _read_stderr(self) -> None:
        proc = self._proc
        if not proc or not proc.stderr:
            return
        for line in proc.stderr:
            text = line.strip()
            if text:
                self._stderr_tail.append(text[:200])
                del self._stderr_tail[:-8]

    def _send(self, payload: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise SessionUnavailable("app-server 未启动")
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise SessionUnavailable("写入 app-server 失败：%s" % exc)

    def _notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        ident = self._next_id
        self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            try:
                line = self._lines.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue  # log lines on stdout are ignored, never parsed as data
            if message.get("id") != ident:
                continue
            if "error" in message:
                error = message["error"] or {}
                raise SessionError("%s 失败：%s" % (method, error.get("message") or error))
            return message.get("result") or {}
        detail = "; ".join(self._stderr_tail[-2:]) if self._stderr_tail else "无 stderr 输出"
        raise SessionTimeout("%s 在 %.0f 秒内没有响应（%s）" % (method, self.timeout, detail))

    # -- public read-only calls ----------------------------------------
    def list_threads(self, project_root: str, limit: int = DEFAULT_LIMIT) -> dict:
        result = self._request("thread/list", {"limit": int(limit), "cwd": project_root})
        data = result.get("data")
        if not isinstance(data, list):
            raise SessionError("thread/list 返回格式异常：缺少 data 数组")
        return {
            "returned": len(data),
            "rows": sort_rows(filter_rows(data, project_root)),
        }


def load_sessions(project_root: str, limit: int = DEFAULT_LIMIT, *,
                  exe: str | None = None, command: list[str] | None = None,
                  timeout: float = DEFAULT_TIMEOUT, no_window: bool = False) -> dict:
    """One-shot read: open app-server, list threads for this project, close it.

    Returns ``{ok, exe, rows, returned, error}``; failures are data, not exceptions,
    because the UI must fall back to manual handoff when Codex is unavailable.

    ``no_window`` is set only by the Tkinter path: a GUI process has no console,
    so Windows would otherwise open a console window for the child.
    """
    exe_path = find_codex_exe() if exe is None else exe
    base = {"ok": False, "exe": exe_path, "rows": [], "returned": 0, "error": ""}
    if not command and not exe_path:
        base["error"] = "找不到 Codex CLI：可设置 AHH_CODEX_EXE，或改用人工填写会话与手动导出。"
        return base
    try:
        with CodexSessions(exe_path, command=command, timeout=timeout,
                           no_window=no_window) as client:
            listing = client.list_threads(project_root, limit=limit)
    except SessionError as exc:
        base["error"] = str(exc)
        return base
    except Exception as exc:  # noqa: BLE001 - a broken host must not kill the window
        base["error"] = "读取会话失败：%s" % exc
        return base
    base.update(ok=True, rows=listing["rows"], returned=listing["returned"])
    return base


def version_of(exe: str, *, timeout: float = 10.0) -> str:
    """Best-effort ``codex --version``; used only as a display string."""
    if not exe:
        return ""
    try:
        done = subprocess.run([exe, "--version"], capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout)
    except Exception:
        return ""
    return (done.stdout or done.stderr or "").strip().splitlines()[-1] if (done.stdout or done.stderr) else ""
