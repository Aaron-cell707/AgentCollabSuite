"""Headless behaviour of the AHH UI: project inspection, task rows, detail text.

Every verdict shown here comes from :mod:`ahh.store` / :mod:`ahh.export`; this
module only formats it. It must stay importable without tkinter so the logic can
be unit-tested on a machine with no display.
"""

from __future__ import annotations

import os

from .. import export
from ..config import ConfigError, load_config
from ..store import PathSafetyError, Store, ahh_state_reason, validate_task_id

INTEGRITY_LABELS = {
    "verified": "VERIFIED",
    "unverified": "UNVERIFIED",
    "failed": "FAILED",
    "missing": "缺失",
}

#: Presentation only. ``not_verified`` means "integrity may match but the file /
#: evidence checks failed", so it must never look like a pass.
LEVEL_TONES = {
    "verified": "ok",
    "unverified": "warn",
    "not_verified": "bad",
    "failed": "bad",
}

STATUS_NOTE = "业务 status 是原 Agent 的自评；integrity 只反映文件与摘要是否一致。两者不能互相替代。"


def inspect_project(path: str) -> dict:
    """Look at a directory without creating anything inside it."""
    raw = (path or "").strip().strip('"')
    result = {
        "root": "",
        "exists": False,
        "is_dir": False,
        "initialized": False,
        "reason": "",
        "error": "",
        "task_count": None,
    }
    if not raw:
        result["error"] = "请先选择或输入项目目录"
        return result
    root = os.path.abspath(os.path.expanduser(raw))
    result["root"] = root
    if not os.path.exists(root):
        result["error"] = "目录不存在：%s" % root
        return result
    if not os.path.isdir(root):
        result["error"] = "不是目录：%s" % root
        return result
    result["exists"] = True
    result["is_dir"] = True
    try:
        result["initialized"], result["reason"] = ahh_state_reason(root)
    except OSError as exc:
        result["error"] = "无法读取目录：%s" % exc
        return result
    if result["initialized"]:
        try:
            config = load_config(root)
            store = Store(root, config)
            result["task_count"] = len(store.list_tasks())
        except (ConfigError, OSError, ValueError) as exc:
            result["error"] = "配置不可用：%s" % exc
    return result


def open_store(root: str) -> Store:
    config = load_config(root)
    config.validate()
    return Store(root, config)


def _mtime(store: Store, task_id: str) -> float:
    try:
        return os.path.getmtime(store.current_path(task_id))
    except OSError:
        return 0.0


def format_time(value) -> str:
    """Render an ISO timestamp for the task table without inventing a timezone."""
    text = str(value or "").strip()
    if not text:
        return "?"
    if text.endswith("Z"):
        return text[:16].replace("T", " ") + " UTC"
    return text[:16].replace("T", " ")


def task_rows(store: Store) -> list[dict]:
    """One row per task. A broken task becomes a row with ``error`` set, never a crash."""
    rows: list[dict] = []
    for task_id in store.list_tasks():
        row = {
            "task_id": task_id,
            "title": "",
            "status": "",
            "revision": "",
            "generated_at": "",
            "integrity": "missing",
            "integrity_label": INTEGRITY_LABELS["missing"],
            "integrity_detail": "",
            "mtime": _mtime(store, task_id),
            "error": "",
        }
        try:
            loaded = store.read(task_id)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            row["error"] = "读取失败：%s" % exc
            rows.append(row)
            continue
        if loaded is None:
            continue
        meta, _sections, _text = loaded
        row["title"] = str(meta.get("title") or "")
        row["status"] = str(meta.get("status") or "")
        row["revision"] = meta.get("revision")
        row["generated_at"] = str(meta.get("generated_at") or "")
        try:
            state = store.integrity_state(task_id)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            state = {"state": "failed", "detail": "读取失败：%s" % exc}
        row["integrity"] = state["state"]
        row["integrity_label"] = INTEGRITY_LABELS.get(state["state"], state["state"])
        row["integrity_detail"] = state.get("detail", "")
        rows.append(row)
    rows.sort(key=lambda item: (item["mtime"], item["task_id"]), reverse=True)
    return rows


def _bullets(items, limit: int | None = None) -> list[str]:
    values = [str(item).strip() for item in (items or []) if str(item).strip()]
    if not values or values == ["(none)"]:
        return ["- (none)"]
    if limit is not None and len(values) > limit:
        return ["- " + item for item in values[:limit]] + ["- …共 %d 条" % len(values)]
    return ["- " + item for item in values]


def _meta_summary(meta: dict) -> list[str]:
    body_hash = str(meta.get("body_hash") or "")
    lines = [
        "- 修订：%s · 生成时间：%s · 记录者：%s" % (
            meta.get("revision"), meta.get("generated_at") or "<未知>", meta.get("generated_by") or "<未记录>"),
        "- 协议：%s · 业务 status：%s" % (meta.get("protocol") or "?", meta.get("status") or "?"),
        "- 会话：%s（仅追踪记录，不构成身份认证）" % (meta.get("session") or "未记录"),
        "- body_hash：%s" % (body_hash[:16] + "…" if body_hash else "（无，正文缺少完整性依据）"),
    ]
    if meta.get("prev"):
        lines.append("- 上一修订：%s" % meta.get("prev"))
    if meta.get("redactions"):
        lines.append("- 写入时脱敏命中：%s 处" % meta.get("redactions"))
    return lines


def detail(store: Store, task_id: str) -> dict:
    """Renderable detail for one task. Raises :class:`PathSafetyError` on a bad id."""
    task_id = validate_task_id(task_id)
    loaded = store.read(task_id)
    if loaded is None:
        raise FileNotFoundError("任务 %s 没有 CURRENT.md" % task_id)
    meta, sections, _text = loaded
    integrity = store.integrity_state(task_id)
    body_hash = meta.get("body_hash")
    blocks: list[tuple[str, list[str]]] = [
        ("修订与来源（原 Agent 记录，未经认证）", _meta_summary(meta)),
        ("原始目标", _bullets(sections.get("goal"))),
        ("验收标准", _bullets(sections.get("acceptance"))),
        ("记录的进度（原 Agent 自评，不等于验收结果）", [
            "- 自评 status：%s（自评不是验收；请按「独立校验」与「必须重新检查」自行判定）"
            % (meta.get("status") or "?"),
        ]),
        ("已完成事项（原 Agent 声称已验证，须自行复核证据）", _bullets(sections.get("verified"))),
        ("尚未完成的事项", _bullets(sections.get("pending"))),
        ("当前阻断 / 失败尝试", _bullets(sections.get("blockers"))),
        ("重要约束与禁止操作（用户已确认）", _bullets(sections.get("constraints"))),
        ("原 Agent 的推断（未验证，不得当事实使用）", _bullets(sections.get("inferred"))),
        ("未经验证的陈述", _bullets(sections.get("unverified"))),
        ("关键技术决策", _bullets(sections.get("decisions"))),
        ("证据索引", _bullets(sections.get("evidence"))),
        ("文件索引（交接时记录）", _file_lines(meta)),
        ("下一步建议与执行前提", _bullets(sections.get("next_steps"))),
        ("接手方必须重新检查", _bullets(sections.get("reverify"))),
        ("正文完整性", [
            "- 结论：%s — %s" % (INTEGRITY_LABELS.get(integrity["state"], integrity["state"]),
                                 integrity.get("detail") or "无说明"),
        ] + ([] if body_hash else ["- 该文件没有 body_hash：正文未受摘要保护，只能审慎使用。"])),
    ]
    return {
        "task_id": task_id,
        "title": str(meta.get("title") or task_id),
        "meta": meta,
        "sections": sections,
        "integrity": integrity,
        "blocks": blocks,
        "warnings": _warnings(meta, integrity),
    }


def _file_lines(meta: dict) -> list[str]:
    entries = meta.get("files") or []
    if not entries:
        return ["- (none)"]
    lines = []
    for entry in entries:
        if entry.get("exists"):
            lines.append("- %s — sha256:%s — %s bytes（交接时）" % (
                entry.get("path"), str(entry.get("sha256"))[:16], entry.get("size")))
        else:
            lines.append("- %s — 交接时已缺失" % entry.get("path"))
    return lines


def _warnings(meta: dict, integrity: dict) -> list[str]:
    warnings = []
    if integrity["state"] == "unverified":
        warnings.append("该交接没有 body_hash：正文完整性未验证，不能宣称全文可信。")
    if integrity["state"] == "failed":
        warnings.append("正文与摘要不一致：不得按其中的断言继续，先排查篡改或损坏。")
    if meta.get("status") == "PASS":
        warnings.append("status=PASS 只是原 Agent 自评，不等于验收通过。")
    return warnings


def render_detail_text(detail_data: dict) -> str:
    lines = ["# %s（%s）" % (detail_data["title"], detail_data["task_id"]), ""]
    for warning in detail_data["warnings"]:
        lines.append("⚠ %s" % warning)
    if detail_data["warnings"]:
        lines.append("")
    for title, body in detail_data["blocks"]:
        lines.append("## %s" % title)
        lines.extend(body)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def verify_lines(report: dict) -> list[str]:
    """Format a ``Store.verify`` report. Nothing is re-checked here."""
    head = "结果：%s · 失败 %s 项 · integrity=%s" % (
        "通过" if report.get("ok") else "未通过", report.get("failed", 0), report.get("integrity"))
    lines = [head]
    for check in report.get("checks") or []:
        mark = "??" if check.get("unverified") else ("ok" if check.get("ok") else "fail")
        lines.append("  [%s] %s: %s" % (mark, check.get("name"), check.get("detail")))
    return lines


def gate_view(level: str, *, label: str = "") -> dict:
    """Presentational mapping of export's four gate levels."""
    tone = LEVEL_TONES.get(level, "muted")
    return {
        "level": level,
        "tone": tone,
        "label": label or level,
        "normal_allowed": level != "failed",
        "diagnostic_allowed": level == "failed",
        "note": (
            "允许导出；这不代表来源已认证，也不代表任务完成。"
            if level == "verified" else
            "允许导出，但正文缺少完整性依据，文件内会有醒目标记。"
            if level == "unverified" else
            "独立检查未通过：导出会被标记为不可独立验证。"
            if level == "not_verified" else
            "正文完整性失败：只能生成诊断材料（QUARANTINE），不能生成可信交接。"
        ),
    }


def summarize_export(result: dict) -> str:
    gate = result.get("gate") or {}
    return "修订 %s · %s · 目标 %s · %s" % (
        result.get("revision"), result.get("format"), result.get("target"),
        gate.get("label") or gate.get("level"))


def normalize_note(text: str, *, limit: int = 20000) -> str:
    value = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = "\n".join(line.rstrip() for line in value.split("\n")).strip()
    if len(value) > limit:
        raise ValueError("补充说明过长（%d 字符，上限 %d）" % (len(value), limit))
    return value


def safe_filename(name: str) -> str:
    """Validate a user-chosen export filename (UI-only rename, content unchanged)."""
    value = (name or "").strip()
    if not value:
        raise ValueError("文件名不能为空")
    if not value.lower().endswith(".md"):
        value += ".md"
    if any(sep and sep in value for sep in (os.sep, os.altsep, "/", "\\")):
        raise ValueError("文件名不能包含路径分隔符")
    if value in (".", "..") or value.startswith("."):
        raise ValueError("文件名不能以点开头")
    invalid = set('<>:"|?*') | {chr(code) for code in range(32)}
    if any(char in invalid for char in value):
        raise ValueError("文件名包含 Windows 不允许的字符")
    return value


def export_hints(gate: dict) -> str:
    """One-line hint under the export buttons, derived from the gate only."""
    if gate.get("normal_allowed"):
        return "默认不覆盖已有文件；如遇同名会单独询问是否覆盖，或允许你另存文件名。"
    return "当前任务只能导出诊断材料；不会生成普通可信交接。"


# ------------------------------------------------------------- manual relay
#: The export tab uses protocol codes; the brief tab uses human labels. They
#: describe the same choice, so one conversion table keeps them from drifting.
TARGET_LABELS = {"generic": "通用", "codex": "Codex", "doubao": "豆包"}
TARGET_CODES = {label: code for code, label in TARGET_LABELS.items()}


def target_code(label: str) -> str:
    return TARGET_CODES.get((label or "").strip(), "generic")


def target_label(code: str) -> str:
    return TARGET_LABELS.get((code or "").strip(), "通用")


#: How the person will move the snapshot; a declaration made on the export tab.
#: The UI shows short labels, the export records the protocol code.
METHOD_LABELS = {
    "manual_paste": "手动粘贴",
    "manual_upload": "手动提供文件",
    "unspecified": "未指定",
}
METHOD_CODES = {label: code for code, label in METHOD_LABELS.items()}


def method_code(label: str) -> str:
    return METHOD_CODES.get((label or "").strip(), "unspecified")


def method_label(code: str) -> str:
    return METHOD_LABELS.get((code or "").strip(), "未指定")


def export_form_fingerprint(form: dict, *, diagnostic: bool = False) -> str:
    """Digest of the export form, built exactly as ``export.build`` will see it."""
    form = form or {}
    route = export.normalize_route(
        target=form.get("target") or "generic",
        agent_label=form.get("target_agent"),
        session_id=form.get("target_session") or "",
        session_origin=form.get("target_session_origin") or "none",
        session_cwd=form.get("target_session_cwd") or "",
        method=form.get("handoff_method") or "unspecified",
    )
    fmt = "audit" if diagnostic else (form.get("fmt") or "full")
    return export.form_fingerprint(fmt=fmt, target=form.get("target") or "generic",
                                  note=form.get("note"), route=route)


def target_binding(agent_label: str, session_text: str, row: dict | None) -> dict:
    """Describe the *manual* destination. Never an identity claim, never a link.

    ``row`` is only a row from the read-only ``thread/list``; AHH does not open,
    resume or write to it. A typed value is a note, not a verified session id.
    """
    code = target_code(agent_label)
    text = (session_text or "").strip()
    row = row if isinstance(row, dict) else None
    if code == "codex":
        if row is not None:
            return {
                "code": code, "kind": "codex_listed", "id": str(row.get("id") or ""),
                "cwd": str(row.get("cwd") or ""),
                "text": "Codex 已有会话 `%s`（只读列表；仅作标识，不会 resume / turn/start；"
                        "请在 Desktop 手动打开）" % (row.get("id") or ""),
            }
        if text:
            return {
                "code": code, "kind": "codex_manual_id", "id": text, "cwd": "",
                "text": "Codex 目标标识 `%s`（手动填写，未核实；AHH 无法打开或控制该会话，"
                        "请手动打开，没有 Deep Link）" % text,
            }
        return {"code": code, "kind": "codex_unspecified", "id": "", "cwd": "",
                "text": "Codex 目标会话未指定；内容由你手动交给某个会话。"}
    if code == "doubao":
        note = "手动标识 `%s`（仅备注）" % text if text else "未指定对话"
        return {
            "code": code, "kind": "doubao_manual", "id": text, "cwd": "",
            "text": "豆包已有对话：%s；请在豆包中手动定位并粘贴，AHH 不读取、不发送。" % note,
        }
    return {
        "code": "generic", "kind": "generic_manual", "id": text, "cwd": "",
        "text": "通用目标：手动粘贴到目标 Agent%s；不假定对方有任何自动接收能力。"
                % (("（备注 `%s`）" % text) if text else ""),
    }


#: Window-local only. Copy/export/prepare are never "delivered"; only the person
#: can say they handed it over, and even then AHH cannot verify the other side.
MANUAL_STAGES = {
    "none": "交接内容：尚未准备（复制与导出都不会发送任何内容）。",
    "prepared": "已准备 r%s · %s（未复制、未送达）。",
    "copied": "已复制 r%s · %s（仅剪贴板，未送达）。",
    "exported": "已导出 r%s · %s → %s（未送达）。",
    "confirmed": "用户已确认手动提供 r%s · %s（AHH 未验证目标是否接收或执行）。",
}


def manual_state_text(stage: str, *, revision=None, gate_level: str = "",
                      path: str = "") -> str:
    if stage not in MANUAL_STAGES:
        stage = "none"
    if stage == "none":
        return MANUAL_STAGES["none"]
    if stage == "exported":
        return MANUAL_STAGES[stage] % (revision, gate_level or "?", path or "?")
    return MANUAL_STAGES[stage] % (revision, gate_level or "?")


def flow_summary(*, source: str, brief_ready: bool, task_id: str | None,
                 revision, gate_level: str, target: str, manual_stage: str) -> str:
    """One line for the whole chain; a status line, not a receipt."""
    source_text = source or "未选择"
    brief_text = "已生成" if brief_ready else "未生成"
    task_text = ("%s r%s · %s" % (task_id, revision, (gate_level or "?").upper())
                 if task_id else "未选择任务")
    stage_text = {"none": "未准备", "prepared": "已准备", "copied": "已复制",
                  "exported": "已导出", "confirmed": "用户确认手动提供"}.get(
                      manual_stage, "未准备")
    return ("来源 %s → 写作指令 %s → 交接 %s → 目标 %s → 手动交付 %s"
            % (source_text, brief_text, task_text, target, stage_text))


def preview_problem(build: dict | None, live: dict | None,
                    current_fingerprint: str = "") -> str:
    """Empty when the preview still describes the bytes and the chosen route.

    A revision change, a byte change, a different target agent/session or a
    different handoff method are all fatal: copying an old preview would carry
    content that no longer matches what the user sees selected.
    """
    if not build:
        return ""
    if live is None:
        return "无法复核当前交接文件；请重新预览。"
    if (build.get("source_sha256") or "") != (live.get("raw_sha256") or ""):
        return ("预览已过期：交接文件已变化（当前 r%s，预览 r%s）；"
                "请重新预览后再复制或导出。" % (live.get("revision"), build.get("revision")))
    if (current_fingerprint and build.get("form_fingerprint")
            and current_fingerprint != build["form_fingerprint"]):
        return ("预览已过期：目标 Agent / 目标会话 / 交接方式 / 格式或补充说明已改变；"
                "请重新预览后再复制或导出。")
    return ""


def empty_detail_message(root: str) -> str:
    return "项目 %s 下没有可显示的交接。" % root


# ---------------------------------------------------------------- delivery tab
#: Presentation only. The wording is deliberately narrower than the states
#: themselves: ``turn/completed`` ends a model turn, it does not accept a task.
DELIVERY_STATE_VIEW = {
    "PREPARED": ("已准备，尚未投递", "muted",
                 "预览已生成；确认之前不会创建会话，也不会发送任何内容。"),
    "CONFIRMED": ("已确认，正在创建会话", "muted",
                  "投递收据已落盘；尚未发出消息。"),
    "SUBMITTING": ("正在发送", "warn",
                   "已写入收据并开始发送。此时不要关闭窗口。"),
    "ACCEPTED": ("已接收（请求已被接受）", "warn",
                 "服务端接受了请求，但模型轮次是否完成仍需单独核对；这不等于任务验收。"),
    "RUNNING": ("模型轮次运行中", "warn",
                "已收到 turn/started；等待 turn/completed。"),
    "COMPLETED": ("模型轮次已结束", "ok",
                  "收到 turn/completed。业务任务仍需按交接文档单独验收，不能据此宣称任务完成。"),
    "FAILED": ("未送达 / 被拒绝", "bad",
               "消息没有被发送（或服务端明确拒绝）。可以修正后重新投递；这只对失败且未发送的情况成立。"),
    "UNKNOWN": ("无法确认是否送达", "bad",
                "请求可能已经发出。系统不会自动重发；请先用只读方式查询历史，或改用手动 Markdown 交接。"),
}

#: A new attempt is only sensible when we know nothing reached the server.
RETRYABLE_ERRORS = {
    "rpc_refused", "thread_failed", "project_mismatch", "source_changed",
    "gate_changed", "source_unreadable",
}


def delivery_state_view(state: str, *, error_class: str = "", detail: str = "") -> dict:
    label, tone, note = DELIVERY_STATE_VIEW.get(
        state, (state or "未知", "muted", "状态未知；请以投递收据为准。"))
    return {
        "state": state,
        "label": label,
        "tone": tone,
        "note": detail or note,
        "retryable": state == "FAILED" and error_class in RETRYABLE_ERRORS,
        "claim_completed": state == "COMPLETED",
    }


def delivery_confirm_text(plan: dict, *, project: str, task_id: str, revision,
                          integrity_label: str, verify_text: str) -> str:
    """The exact consent text for one attempt. No widget reads happen here."""
    warnings = list(plan.get("warnings") or [])
    lines = [
        "即将向一个全新的 Codex 会话发送一次真实交接。请逐项确认：",
        "",
        "· 目标会话：新建（不复用、不恢复任何历史 Desktop 线程）",
        "· 这是一次真实模型调用，可能消耗额度，并创建 Codex 会话历史",
        "· 目标工作区：%s" % plan.get("target_cwd"),
        "· 权限：沙箱 read-only（只读），审批策略 never（不会自动批准任何提权请求）",
        "· 只读模型仍可能读取该工作区中可访问的文件；本次不会写项目源码",
        "· 来源项目：%s" % project,
        "· 交接任务：%s · 修订 %s · 完整性 %s" % (task_id, revision, integrity_label),
        "· 独立校验：%s" % verify_text,
        "· 实际内容：见「投递预览」面板（%d 字符，含交接正文与核验说明）" % len(
            plan.get("payload_text") or ""),
        "· 已安装的 AHH 全局 Hook 可能在目标项目的 .handoff/.state/hook.log 写入运行日志（正常副作用）",
        "· Codex Desktop 可能需要刷新后才能看到新线程；不代表实时同步",
        "· 请求超时不等于消息一定未送达；UNKNOWN 状态不会自动重试",
        "· 手动 Markdown 导出始终独立可用，通信失败不影响它",
        "",
        "确认只对本次投递有效，不会授权以后的操作。",
    ]
    if plan.get("needs_extra_confirm"):
        lines.insert(4, "· 注意：该交接的完整性未达到 VERIFIED（%s），发送内容会带有醒目标记。"
                     % plan.get("gate_level"))
    if warnings:
        lines.append("")
        lines.append("生成提示：")
        lines.extend("· " + item for item in warnings[:5])
    return "\n".join(lines)


def summarize_delivery(result: dict) -> str:
    return "状态 %s · thread %s · turn %s" % (
        result.get("state") or "?", result.get("thread_id") or "未创建",
        result.get("turn_id") or "无")


def delivery_recovery(result: dict) -> str:
    """What the person can do next; never promises a delivery we cannot prove."""
    state = result.get("state") or ""
    if state == "COMPLETED":
        return ("模型轮次已结束。请另行验收业务任务；可在 Codex Desktop 刷新后核对线程，"
                "或继续使用导出的 Markdown。")
    if state == "UNKNOWN":
        return ("无法确认是否送达，系统不会自动重发。请先用只读方式查询该线程历史，"
                "或改用「导出 Markdown」手动交接。")
    if state == "FAILED":
        if result.get("error_class") in RETRYABLE_ERRORS:
            return "消息未发出。可修正原因后重新生成预览并再次确认投递；也可以改用手动 Markdown。"
        return "投递未完成。请按错误说明处理后重新预览；手动 Markdown 始终可用。"
    return "请以投递收据与状态说明为准；不确定时不要重复发送。"
