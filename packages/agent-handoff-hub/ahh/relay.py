"""R8-C3-A: preparing a safe relay to an *existing* Codex thread.

What this module is
-------------------
A read-only analysis layer, not a sender. It turns metadata a person already
selected (``thread/list`` row, optional ``thread/read``, optional
``thread/loaded/list``) into one of two verdicts:

* **manual only** — the historical thread cannot be written to safely;
* **auto** — reserved for a future release that has a real exclusivity signal.

Today ``auto`` is unreachable by design. The Codex app-server exposes no
cross-process "this thread is mine" lock:

* ``thread/loaded/list`` returns ids "currently loaded in memory" of *that
  server process only*; a second process cannot see the Desktop's loaded set;
* ``thread/resume`` has no exclusive/lease parameter — for a running thread
  it "rejoins that thread" only inside the same process; another process
  loads the rollout from disk instead;
* ``thread/status/changed`` is a notification from the server that holds the
  thread, so it says nothing about the other process;
* ``status: notLoaded`` means "this server has not loaded it", **not** "no
  one else is using it".

Therefore any claim that a historical thread is safe to write would be a
guess. Guessing here can corrupt a live Desktop conversation, so the gate
stays closed until an exclusivity signal is verified on this machine.

What it deliberately does NOT do
--------------------------------
* No ``thread/resume``, no ``turn/start``, no message is ever sent.
* No sandbox/model/approval override: the prepared params carry only the
  thread id (and ``excludeTurns`` to avoid hydrating full history).
* No Codex database access, no Desktop UI automation, no config write.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

ROLE_SOURCE = "source"
ROLE_TARGET = "target"
ROLES = (ROLE_SOURCE, ROLE_TARGET)

MODE_MANUAL = "manual"
MODE_AUTO = "auto"

#: Reason codes are stable so tests and the UI can assert them verbatim.
R_THREAD_MISSING = "thread_id_missing"
R_THREAD_MISMATCH = "thread_id_mismatch"
R_CWD_MISMATCH = "cwd_mismatch"
R_NOT_LOADED = "status_not_loaded"
R_ACTIVE = "status_active"
R_SYSTEM_ERROR = "status_system_error"
R_STATUS_UNKNOWN = "status_unknown"
R_LOADED_CONFLICT = "loaded_conflict"
R_NO_EXCLUSIVITY = "no_cross_process_exclusivity"
R_RESUME_FAILED = "resume_failed"
R_RESUME_ID_MISMATCH = "resume_id_mismatch"
R_NO_DIRECT_INPUT = "no_direct_input"
R_SOURCE_NO_WRITE = "source_write_not_permitted"
R_SOURCE_CONTEXT = "source_context_unproven"
R_NOT_CONFIRMED = "user_not_confirmed"

#: The single fact that keeps auto mode closed. Flipping this to True is a
#: separate, evidence-backed decision; see ACCEPTANCE.md R8-C3-A.
EXCLUSIVITY_AVAILABLE = False

C_EXCLUSIVITY = (
    "app-server 没有跨进程独占信号：thread/loaded/list 只反映当前进程的内存状态，"
    "thread/resume 也没有锁/租约参数；另一个进程（Desktop）可能同时写同一 rollout。"
)


def _norm(path: str | None) -> str:
    value = str(path or "").strip().replace("/", "\\")
    return value.rstrip("\\").lower()


@dataclass(frozen=True)
class ResumeRequest:
    """Typed input for one future ``thread/resume`` — prepared, never sent.

    ``rpc_params`` intentionally contains no ``cwd`` / ``model`` / ``sandbox`` /
    ``approvalPolicy``: those must be inherited from the thread's persisted
    state, never overridden by AHH. Passing a sandbox here would be a silent
    privilege change.
    """

    thread_id: str
    expected_cwd: str
    role: str = ROLE_TARGET

    def __post_init__(self):
        if self.role not in ROLES:
            raise ValueError("role 只能是 source / target")
        if not str(self.thread_id or "").strip():
            raise ValueError("thread_id 不能为空")

    def rpc_params(self) -> dict:
        return {"threadId": str(self.thread_id), "excludeTurns": True}


@dataclass(frozen=True)
class ThreadSnapshot:
    """The metadata a decision may rely on. Everything else is unknown."""

    thread_id: str
    cwd: str
    status: str
    active_flags: tuple[str, ...] = ()
    direct_input: bool | None = None
    exists: bool = True
    sandbox_type: str = ""
    model: str = ""
    approval_policy: str = ""

    @classmethod
    def from_thread(cls, thread: dict, *, exists: bool = True,
                    sandbox_type: str = "", model: str = "",
                    approval_policy: str = "") -> "ThreadSnapshot":
        status = thread.get("status")
        if isinstance(status, dict):
            status_type = str(status.get("type") or "")
            flags = status.get("activeFlags") or []
        else:
            status_type = str(status or "")
            flags = []
        flags = tuple(str(flag) for flag in flags if flag)
        raw_direct = thread.get("canAcceptDirectInput")
        direct = bool(raw_direct) if raw_direct is not None else None
        return cls(
            thread_id=str(thread.get("id") or ""),
            cwd=str(thread.get("cwd") or ""),
            status=status_type,
            active_flags=flags,
            direct_input=direct,
            exists=exists,
            sandbox_type=str(sandbox_type or ""),
            model=str(model or ""),
            approval_policy=str(approval_policy or ""),
        )


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class Verdict:
    thread_id: str
    role: str
    mode: str
    reasons: tuple[str, ...]
    checks: tuple[Check, ...]
    summary: str

    @property
    def auto_allowed(self) -> bool:
        return self.mode == MODE_AUTO


def _check(checks: list[Check], reasons: list[str], ok: bool, code: str, detail: str) -> None:
    checks.append(Check(code, ok, detail))
    if not ok:
        reasons.append(code)


def _has_usable_status(status: str) -> bool:
    return status in ("notLoaded", "idle", "active", "systemError")


def assess(snapshot: ThreadSnapshot | None, *,
           expected_thread_id: str, expected_cwd: str,
           role: str = ROLE_TARGET, user_confirmed: bool = False,
           loaded_ids: tuple[str, ...] = (),
           source_writable: bool | None = None) -> Verdict:
    """Decide whether an existing thread may be written to.

    Every path that would return ``MODE_AUTO`` requires
    ``EXCLUSIVITY_AVAILABLE``; since that is False, the honest result today is
    always ``MODE_MANUAL`` with explicit reasons.
    """
    if role not in ROLES:
        raise ValueError("role 只能是 source / target")
    expected = str(expected_thread_id or "").strip()
    checks: list[Check] = []
    reasons: list[str] = []

    if not expected:
        _check(checks, reasons, False, R_THREAD_MISSING, "没有明确的 threadId")
    if snapshot is None:
        _check(checks, reasons, False, R_THREAD_MISSING, "未读取到该会话的元数据")
        snapshot = ThreadSnapshot(thread_id="", cwd="", status="", exists=False)

    if expected and snapshot.exists and snapshot.thread_id != expected:
        _check(checks, reasons, False, R_THREAD_MISMATCH,
               "读回 threadId=%r 与选定 %r 不一致（同名会话不能按标题匹配）"
               % (snapshot.thread_id, expected))
    elif expected and snapshot.exists:
        _check(checks, reasons, True, "thread_id_match", "threadId 精确匹配")

    if snapshot.cwd and _norm(snapshot.cwd) == _norm(expected_cwd):
        _check(checks, reasons, True, "cwd_match", "cwd 与项目一致")
    else:
        _check(checks, reasons, False, R_CWD_MISMATCH,
               "会话 cwd=%r 与项目 %r 不一致" % (snapshot.cwd, expected_cwd))

    if not _has_usable_status(snapshot.status):
        _check(checks, reasons, False, R_STATUS_UNKNOWN,
               "会话状态缺失或未知（%r）" % (snapshot.status,))
    elif snapshot.status == "systemError":
        _check(checks, reasons, False, R_SYSTEM_ERROR, "会话状态为 systemError")
    elif snapshot.status == "active":
        detail = "会话处于 active" + ("（%s）" % "、".join(snapshot.active_flags)
                                     if snapshot.active_flags else "")
        _check(checks, reasons, False, R_ACTIVE, detail)
    elif snapshot.status == "notLoaded":
        _check(checks, reasons, False, R_NOT_LOADED,
               "notLoaded 只表示当前 app-server 未加载；不能据此断定没有别处在写")
    else:  # idle
        _check(checks, reasons, True, "status_idle", "会话 idle（仅当前进程视角）")

    if expected and expected in tuple(loaded_ids or ()):
        _check(checks, reasons, False, R_LOADED_CONFLICT,
               "当前 app-server 已加载该会话；不能确认另一窗口/进程是否正在使用")

    if role == ROLE_SOURCE:
        if source_writable is True:
            _check(checks, reasons, True, "source_writable", "已证明具备工作区写权限")
        else:
            _check(checks, reasons, False, R_SOURCE_NO_WRITE,
                   "来源会话不具备可证明的工作区写权限；不得为保存交接而提升沙箱")

    if user_confirmed:
        _check(checks, reasons, True, "user_confirmed", "用户已确认这一次目标")
    else:
        _check(checks, reasons, False, R_NOT_CONFIRMED, "用户尚未确认这一次目标")

    # The hard stop, always evaluated last so it is never masked.
    _check(checks, reasons, EXCLUSIVITY_AVAILABLE, R_NO_EXCLUSIVITY, C_EXCLUSIVITY)

    mode = MODE_AUTO if (not reasons) else MODE_MANUAL
    if mode == MODE_AUTO:
        summary = "历史会话可自动接力（需独占信号，当前版本不存在）"
    else:
        summary = "历史会话只能手动接力：%s" % "、".join(reasons)
    return Verdict(thread_id=expected or snapshot.thread_id, role=role, mode=mode,
                   reasons=tuple(reasons), checks=tuple(checks), summary=summary)


def resume_checks(request: ResumeRequest, response: dict | None) -> tuple[Check, ...]:
    """Validate a resume reply without trusting it.

    The only acceptable outcome is the *same* thread id coming back, at the same
    cwd, with no silent override of model/sandbox/approval. Any deviation is a
    failed check, never a warning.
    """
    checks: list[Check] = []
    if not isinstance(response, dict):
        checks.append(Check(R_RESUME_FAILED, False, "没有 resume 响应"))
        return tuple(checks)
    thread = response.get("thread") if isinstance(response.get("thread"), dict) else {}
    got_id = str(thread.get("id") or "")
    checks.append(Check(
        R_RESUME_ID_MISMATCH, got_id == str(request.thread_id),
        "resume 返回 threadId=%r，请求=%r" % (got_id, request.thread_id)))
    got_cwd = str(thread.get("cwd") or response.get("cwd") or "")
    checks.append(Check(
        R_CWD_MISMATCH, _norm(got_cwd) == _norm(request.expected_cwd),
        "resume 返回 cwd=%r，期望=%r" % (got_cwd, request.expected_cwd)))
    sandbox = response.get("sandbox")
    if isinstance(sandbox, dict):
        sandbox_type = str(sandbox.get("type") or "")
    else:
        sandbox_type = str(sandbox or "")
    checks.append(Check(
        "sandbox_reported", bool(sandbox_type),
        "恢复后的沙箱：%s" % (sandbox_type or "未报告（不可据此视为安全）")))
    approval = response.get("approvalPolicy")
    checks.append(Check(
        "approval_reported", approval is not None,
        "恢复后的审批策略：%s" % ("未报告" if approval is None else approval)))
    raw_direct = thread.get("canAcceptDirectInput")
    direct = bool(raw_direct) if raw_direct is not None else False
    checks.append(Check(
        R_NO_DIRECT_INPUT, direct,
        "恢复后会话语义 canAcceptDirectInput=%r" % (raw_direct,)))
    return tuple(checks)


def resume_snapshot(request: ResumeRequest, response: dict | None) -> ThreadSnapshot | None:
    """Build the post-resume snapshot used for the second gate pass."""
    if not isinstance(response, dict):
        return None
    thread = response.get("thread") if isinstance(response.get("thread"), dict) else {}
    sandbox = response.get("sandbox")
    sandbox_type = (str(sandbox.get("type") or "") if isinstance(sandbox, dict)
                    else str(sandbox or ""))
    approval = response.get("approvalPolicy")
    return ThreadSnapshot.from_thread(
        thread,
        sandbox_type=sandbox_type,
        model=str(response.get("model") or ""),
        approval_policy="" if approval is None else str(approval),
    )


def source_writable(snapshot: ThreadSnapshot | None) -> bool | None:
    """Whether the source thread can save files *without* AHH elevating it.

    Only a reported write-capable sandbox counts. A missing report is ``None``
    (unknown), which the gate treats as a refusal, not as permission.
    """
    if snapshot is None or not snapshot.sandbox_type:
        return None
    return snapshot.sandbox_type in ("workspaceWrite", "dangerFullAccess")


def apply_status_event(snapshot: ThreadSnapshot, method: str,
                       params: dict) -> ThreadSnapshot | None:
    """Fold a ``thread/status/changed`` notification into a snapshot.

    Returns ``None`` when the event is not about this thread. A status push is
    evidence about *the server that sent it* only; it never proves that no
    other process is writing.
    """
    if str(method or "") != "thread/status/changed":
        return None
    if not isinstance(params, dict):
        return None
    if str(params.get("threadId") or "") != snapshot.thread_id:
        return None
    status = params.get("status") or {}
    if not isinstance(status, dict):
        return None
    return ThreadSnapshot(
        thread_id=snapshot.thread_id,
        cwd=snapshot.cwd,
        status=str(status.get("type") or ""),
        active_flags=tuple(str(flag) for flag in (status.get("activeFlags") or []) if flag),
        direct_input=snapshot.direct_input,
        exists=snapshot.exists,
        sandbox_type=snapshot.sandbox_type,
        model=snapshot.model,
        approval_policy=snapshot.approval_policy,
    )


def capability_matrix() -> dict:
    """What the UI is allowed to promise, in one place."""
    return {
        "target_new_thread": {"mode": MODE_AUTO, "available": True,
                              "note": "现有新建会话路径不变（逐次确认）"},
        "target_existing_thread": {"mode": MODE_MANUAL, "available": False,
                                   "reasons": [R_NO_EXCLUSIVITY, R_LOADED_CONFLICT],
                                   "note": "没有跨进程独占信号；不开放自动投递"},
        "source_auto_write": {"mode": MODE_MANUAL, "available": False,
                              "reasons": [R_NO_EXCLUSIVITY, R_SOURCE_NO_WRITE],
                              "note": "不得为写交接而提升既有线程的沙箱"},
        "source_manual": {"mode": MODE_MANUAL, "available": True,
                          "note": "生成写作指令，用户粘贴到原对话"},
        "manual_markdown": {"mode": MODE_MANUAL, "available": True,
                            "note": "始终可用，独立于任何投递"},
    }


CAP_LINE = "历史会话接力：未开放（无跨进程独占信号）"


def capability_text(verdict: Verdict | None = None) -> str:
    if verdict is None:
        return CAP_LINE
    return "%s；%s" % (CAP_LINE, verdict.summary)
