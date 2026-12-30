"""Read-only Markdown export of a saved handoff.

What this is
------------
A *snapshot*: one Markdown file a person or another agent can read without the AHH
toolchain. It is deliberately not a second ``CURRENT.md`` — it carries no ``ahh-meta``
block, uses different heading syntax so ``protocol.parse`` cannot mistake it for a
handoff, and is never written back into ``.handoff``.

Why a separate module instead of a script
-----------------------------------------
R8-B2 needs the same three steps the CLI needs: read one fixed snapshot, gate it on
integrity/verify, render it for a format and a target. Keeping them as pure functions
means the UI imports them instead of shelling out, and the tests can exercise every
gate without a window.

Safety properties this module keeps
-----------------------------------
* The source text is read once and its sha256 remembered; the file is re-read before
  returning and again before writing, so a mid-export edit aborts instead of mixing
  two revisions.
* ``integrity == failed`` never yields a normal handoff — only a diagnostic file whose
  name and banner say so.
* File-layer verify failures are reported as "not independently verified" even when
  the digest matches; the two checks are never collapsed into one "verified".
* Secret-pattern hits block the export unless the caller explicitly accepts them, and
  the banner never claims a full scrub.
* The "current route" section is generated only from the caller's explicit choices
  (target agent, target session, handoff method). It never reads the handoff body to
  guess a destination, never invents a session id, and never rewrites the original
  body: the old plan stays where the source agent wrote it, clearly marked as history.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

from . import protocol
from .redact import redact_text
from .store import _atomic_write, Store

FORMATS = ("full", "lite", "audit")
TARGETS = ("generic", "codex", "doubao")

#: How the person intends to move the snapshot to the target. This is a
#: declaration made at export time, never an inferred or automatic action.
ROUTE_METHODS = ("manual_paste", "manual_upload", "unspecified")
ROUTE_METHOD_LABELS = {
    "manual_paste": "手动粘贴（由人把内容粘贴到目标会话）",
    "manual_upload": "手动提供文件（把导出的 .md 交给或上传给目标）",
    "unspecified": "未指定（仅记录，由人决定交接方式）",
}
SESSION_ORIGINS = ("listed", "manual", "none")
SESSION_ORIGIN_LABELS = {
    "listed": "只读会话列表（Codex thread/list；仅作标识，不连接、不恢复、不发送）",
    "manual": "界面手动填写（未核实该会话存在或属于本项目）",
    "none": "未提供",
}
AGENT_LABELS = {"generic": "通用", "codex": "Codex", "doubao": "豆包"}

#: Deliberately narrow: only phrasings that describe *creating a new session*.
#: A bare "新会话" is not enough (ordinary handoffs say "新会话可继续").
_NEW_SESSION_RE = re.compile(
    r"全新的[^。\n]{0,24}?会话|新建(?:一个)?[^。\n]{0,24}?会话|新开(?:一个)?[^。\n]{0,24}?会话"
)

_LEVELS = {
    "verified": "VERIFIED（完整性摘要匹配且独立检查全部通过；不代表任务完成，也不构成来源认证）",
    "unverified": "UNVERIFIED（历史文件缺少 body_hash：正文未经完整性保护，只可审慎使用）",
    "not_verified": "NOT INDEPENDENTLY VERIFIED（完整性摘要可能匹配，但文件层或证据检查未通过）",
    "failed": "DIAGNOSTIC ONLY（完整性校验失败，本文件不得作为可信交接）",
}

_SENSITIVE_PATH = re.compile(
    r"(?i)(^|[\\/])(\.env(\.\w+)?|secrets?|credentials?|id_rsa|id_ed25519)(\.\w+)?([\\/]|$)"
    r"|\.(pem|key|pfx|p12|jks|keystore)$"
)
_ABS_PATH = re.compile(r"^([A-Za-z]:[\\/]|/)")


class ExportError(Exception):
    """A refusal that must be explained to the user, not raised as a traceback."""


class GateBlocked(ExportError):
    """Integrity failed, so only a diagnostic export is allowed."""


class SourceChangedError(ExportError):
    """The source file changed while the snapshot was being built."""


def _stamp() -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())


def _clean_id(value) -> str:
    """One line, bounded length: a session id is a label, not free-form prose."""
    text = str(value or "").replace("\r", " ").replace("\n", " ")
    text = "".join(char for char in text if ord(char) >= 32).strip()
    return text[:200]


def _same_path(left: str, right: str) -> bool:
    if not left or not right:
        return False
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _route_state(target: str, session_id: str) -> str:
    if target == "codex":
        return ("已指定目标会话（仅标识，不 resume / 不 turn/start）" if session_id
                else "未指定目标会话（不编造会话 ID）")
    if target == "doubao":
        return ("已记录豆包对话标识（仅备注）" if session_id
                else "未指定具体对话（豆包端只能手动定位）")
    return ("已记录目标标识（仅备注，不假定对方能自动接收）" if session_id
            else "仅指定目标 Agent（不假定对方有任何自动接收能力）")


def normalize_route(
    *,
    target: str,
    agent_label: str | None = None,
    session_id: str | None = "",
    session_origin: str | None = "none",
    session_cwd: str | None = "",
    method: str = "unspecified",
) -> dict:
    """Turn the caller's explicit choices into one routing record.

    Nothing here is inferred from the handoff body: an empty session id stays
    empty, and a Codex thread id is downgraded to "manual" when the chosen
    target is not Codex — a copied id must not masquerade as a live binding.
    """
    if target not in TARGETS:
        raise ExportError("目标必须是 %s，收到 %r" % ("/".join(TARGETS), target))
    if method not in ROUTE_METHODS:
        raise ExportError("交接方式必须是 %s，收到 %r" % ("/".join(ROUTE_METHODS), method))
    label = (agent_label or "").strip()[:60] or AGENT_LABELS.get(target, "通用")
    sid = _clean_id(session_id)
    origin = session_origin if session_origin in SESSION_ORIGINS else ("manual" if sid else "none")
    if not sid:
        origin = "none"
    if target != "codex" and origin == "listed":
        origin = "manual"
    return {
        "agent_code": target,
        "agent_label": label,
        "session_id": sid,
        "session_origin": origin,
        "session_cwd": _clean_id(session_cwd),
        "method": method,
        "method_label": ROUTE_METHOD_LABELS[method],
        "state": _route_state(target, sid),
    }


def form_fingerprint(*, fmt: str, target: str, note: str | None, route: dict) -> str:
    """Digest of the choices a preview was built from.

    Copy / export compare this against the current widgets, so a changed target
    or handoff method invalidates an old preview just like changed bytes do.
    """
    payload = {
        "fmt": fmt,
        "target": target,
        "note": (note or "").strip(),
        "agent": route.get("agent_code", ""),
        "agent_label": route.get("agent_label", ""),
        "session": route.get("session_id", ""),
        "session_origin": route.get("session_origin", ""),
        "session_cwd": route.get("session_cwd", ""),
        "method": route.get("method", ""),
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _route_warnings(route: dict, sections: dict, root: str) -> list[str]:
    """Non-blocking hints about the route; never rewrites the handoff body."""
    warnings: list[str] = []
    body = "\n".join(str(item) for values in (sections or {}).values() for item in values)
    hits = _NEW_SESSION_RE.findall(body)
    if hits and route["session_id"]:
        warnings.append(
            "正文（第 3 节起）有 %d 处“%s”这类历史表述，与当前路由的已有会话 `%s` 不一致："
            "以第 1 节为准；原文保留、未改写。" % (len(hits), hits[0], route["session_id"]))
    if route["session_id"] and route["session_origin"] == "manual":
        warnings.append(
            "目标会话 `%s` 是手动填写的标识，未核实其存在：AHH 不读取、不恢复、不发送。"
            % route["session_id"])
    if route["session_cwd"] and root and not _same_path(route["session_cwd"], root):
        warnings.append(
            "目标会话记录的项目（%s）与本次交接项目（%s）不一致，请确认选择。"
            % (route["session_cwd"], root))
    if route["method"] == "unspecified":
        warnings.append("未声明交接方式：接手方无法从文件判断应粘贴还是上传。")
    return warnings


def _route_lines(route: dict, warnings: list[str], *, revision, body_hash: str) -> list[str]:
    fence = "``" if "`" in route["session_id"] else "`"
    lines = [
        "## 1. 当前路由（本次交接目标；由导出时的显式选择生成）",
        "",
        "> 本节由 AHH 按你在界面上的选择生成，描述“现在交给谁、怎么交”。",
        "> 它不是原 Agent 撰写的正文，也不改写正文；正文里的旧计划按历史内容保留。",
        "",
        "- 目标 Agent：%s（代码 `%s`）" % (route["agent_label"], route["agent_code"]),
    ]
    if route["session_id"]:
        lines.append("- 目标会话：%s%s%s" % (fence, route["session_id"], fence))
        lines.append("  - 标识来源：%s" % SESSION_ORIGIN_LABELS[route["session_origin"]])
        if route["session_cwd"]:
            lines.append("  - 列表记录的项目：`%s`（只读值，未核实仍存在）" % route["session_cwd"])
    else:
        lines.append("- 目标会话：未指定（AHH 不编造会话 ID；请在目标客户端手动选择）")
    lines.append("- 交接方式：%s" % route["method_label"])
    lines.append("- 路由状态：%s" % route["state"])
    lines.append(
        "- 与正文的边界：第 3 节起的正文由交接文件解析后**重新渲染**（内容未被改写，但不是字节级副本："
        "渲染会加行前缀、按节归类、按条数上限截断）；其来源是修订 %s / body_hash %s 的同一次读取。"
        "其中“目标 / 下一步 / 计划”是原 Agent 撰写时的历史意图。若与本节的当前路由冲突，"
        "以本节为准；原 Agent 的正文没有被改写。"
        % (revision, ("`%s`" % body_hash) if body_hash else "无（legacy）"))
    if warnings:
        lines.append("")
        lines.append("**路由提示（非阻断）**")
        lines.append("")
        lines.extend("- ⚠ " + item for item in warnings)
    lines.append("")
    return lines


def history_path(store: Store, task_id: str, revision: int) -> str:
    """Existing history file for that revision, or ``''`` — never a fabricated path."""
    directory = store.history_dir(task_id)
    suffix = "-r%d.md" % revision
    if not os.path.isdir(directory):
        return ""
    candidates = sorted(name for name in os.listdir(directory) if name.endswith(suffix))
    return os.path.join(directory, candidates[-1]) if candidates else ""


def snapshot(store: Store, task_id: str, *, revision: int | None = None) -> dict:
    """Read one fixed snapshot of ``CURRENT.md`` or of a history revision.

    Returns the raw bytes' digest alongside the parsed document so callers can prove
    they exported exactly what they read.
    """
    current = store.current_path(task_id)
    if revision is None:
        path, source = current, "current"
    else:
        path = history_path(store, task_id, revision)
        if not path:
            current_meta = None
            if os.path.isfile(current):
                try:
                    with open(current, "rb") as handle:
                        current_meta = protocol.parse(handle.read().decode("utf-8"))[0]
                except (OSError, UnicodeDecodeError):
                    current_meta = None
            hint = ""
            if current_meta and current_meta.get("revision") == revision:
                hint = "（该修订号是当前文件的修订，请省略 --revision）"
            raise ExportError(
                "任务 %s 不存在修订 %s 的历史文件%s；AHH 不会伪造旧版本。" % (task_id, revision, hint)
            )
        source = "history"

    if not os.path.isfile(path):
        raise ExportError("任务 %s 没有已保存的交接（%s 不存在）" % (task_id, current))

    try:
        with open(path, "rb") as handle:
            raw = handle.read()
    except OSError as exc:
        raise ExportError("读取交接文件失败：%s" % exc)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ExportError("交接文件不是合法 UTF-8（%s）；无法导出。" % exc)
    meta, sections, _ = protocol.parse(text)
    return {
        "task_id": task_id,
        "path": path,
        "source": source,
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "text": text,
        "meta": meta,
        "sections": sections,
        "revision": meta.get("revision"),
    }


def assess(store: Store, task_id: str, snap: dict) -> dict:
    """Combine integrity and independent checks into one gate verdict."""
    meta = snap["meta"]
    structure_checks = [
        {"name": "structure", "ok": False, "detail": failure}
        for failure in protocol.required_failures(meta)
    ]
    if not structure_checks:
        structure_checks.append(
            {"name": "structure", "ok": True, "detail": "protocol/status/meta present"}
        )
    integrity, body_check = store.integrity_report(meta, snap["text"])

    if snap["source"] == "current":
        report = store.verify(task_id)
        checks = list(report["checks"])
        ok = bool(report["ok"])
        failed = int(report["failed"])
        integrity = report["integrity"]
        note = ""
    else:
        checks = structure_checks + [body_check]
        failed = len([check for check in checks if not check["ok"]])
        ok = failed == 0 and integrity != "failed"
        note = "历史修订：只校验结构与 body_hash，未执行文件层复核（当前工作区不代表该修订的工作区）"

    if integrity == "failed":
        level = "failed"
    elif not ok:
        level = "not_verified"
    elif integrity == "unverified":
        level = "unverified"
    else:
        level = "verified"

    body = next((check for check in checks if check["name"] == "body"), None)
    label = _LEVELS[level]
    if level == "verified" and snap["source"] == "history":
        label = "VERIFIED（仅正文与元数据一致；该历史修订的文件层未复核）"
    return {
        "level": level,
        "label": label,
        "integrity": integrity,
        "ok": ok,
        "failed": failed,
        "checks": checks,
        "body_detail": (body or {}).get("detail", ""),
        "note": note,
    }


def _bullets(sections: dict, key: str, limit: int | None = None) -> list[str]:
    items = list(sections.get(key) or [])
    if not items or items == ["- (none)"]:
        return ["- (none)"]
    if limit is not None and len(items) > limit:
        items = items[:limit] + ["- …共 %d 条，其余见「审计版」或原文件" % len(sections.get(key) or [])]
    return ["- " + item.lstrip("- ") for item in items]


def _count(sections: dict, key: str) -> int:
    items = [item for item in (sections.get(key) or []) if item != "- (none)"]
    return len(items)


def _session_line(meta: dict, source_agent: str | None, session: str | None, assoc: dict | None) -> tuple[str, str]:
    """(display, origin) — an unauthenticated trace value, never an identity claim."""
    recorded = (meta.get("session") or "").strip()
    if recorded:
        return recorded, "CURRENT.md 元数据记录"
    if session and session.strip():
        return session.strip(), "导出时由用户提供"
    if assoc and (assoc.get("session") or "").strip():
        return assoc["session"].strip(), "本地关联记录（未认证）"
    return "", "未提供"


def _ref_warnings(meta: dict, sections: dict, root: str) -> tuple[list[str], list[str]]:
    """(absolute-path notes, sensitive-path notes) — hints, not a scrub."""
    absolute, sensitive = [], []
    refs: list[tuple[str, str]] = []
    for entry in meta.get("files") or []:
        refs.append(("文件变更", str(entry.get("path") or "")))
    for bullet in sections.get("evidence") or []:
        match = re.search(r"(?:\(file\)|\(test\)|\(command\))\s*:\s*(.*?)(?:\s*→|$)", bullet)
        if match:
            refs.append(("证据", match.group(1).strip()))
    seen = set()
    for origin, ref in refs:
        if not ref or ref in seen or ref.startswith("[REDACTED"):
            continue
        seen.add(ref)
        if _ABS_PATH.match(ref):
            inside = ref.lower().startswith(root.lower())
            if not inside:
                absolute.append("%s 指向项目根之外：%s（仅在本机有效）" % (origin, ref))
        elif _SENSITIVE_PATH.search(ref):
            sensitive.append("%s 疑似敏感文件：%s" % (origin, ref))
    return absolute, sensitive


def _render_checks(checks: list[dict], *, all_items: bool, limit: int = 4) -> list[str]:
    def line(check: dict) -> str:
        mark = "[??]" if check.get("unverified") else ("[ok]" if check["ok"] else "[fail]")
        return "- %s %s: %s" % (mark, check["name"], check["detail"])

    if all_items:
        return [line(check) for check in checks]
    failed = [check for check in checks if not check["ok"]]
    unverified = [check for check in checks if check.get("unverified")]
    lines = [line(check) for check in failed[:limit]]
    lines.extend(line(check) for check in unverified[:1])
    if len(failed) > limit:
        lines.append("- …另有 %d 项失败，见「审计版」" % (len(failed) - limit))
    if not lines:
        lines.append("- [ok] 没有失败项（共 %d 项检查）" % len(checks))
    return lines


def _target_footer(target: str, root: str, task_id: str, revision, route: dict | None = None) -> list[str]:
    """Delivery guidance that matches the route chosen in this export.

    The old footer told every Codex reader to "paste this file's path into the new
    session" — wrong twice: it assumed a *new* session even when the route named an
    existing one, and it assumed the target can read this machine's filesystem.
    Both assumptions are now dropped: two delivery methods are always stated
    (copy the text, or upload the file), and a local path is only offered as an
    option for a target that runs on the same machine.
    """
    route = route or {}
    sid = str(route.get("session_id") or "").strip()
    method = route.get("method") or "unspecified"
    resume = "  `ahh.cmd \"%s\" resume --task %s`" % (root, task_id)
    both = [
        "- 两种交付方式（任选其一；**不要假定目标会话能读本机路径**）：",
        "  1. 复制正文：在 AHH 的「导出 Markdown」页点「复制内容」，粘贴到目标会话。",
        "  2. 上传文件：把本 `.md` 文件附加/上传给目标；对方读不到本机路径时，只能用它或复制正文。",
    ]
    if method == "manual_paste":
        both.append("  （本次在 AHH 里声明的是「手动粘贴」，但上传同样有效，由你决定。）")
    elif method == "manual_upload":
        both.append("  （本次在 AHH 里声明的是「手动提供文件」，但粘贴同样有效，由你决定。）")

    if target == "codex":
        head = ["## 目标宿主：Codex"]
        if sid:
            head += [
                "",
                "- 本次目标是**已有会话** `%s`（见第 1 节）：请在 Codex Desktop 里人工打开该会话，"
                "把内容交给它。" % sid,
                "- AHH 不会 resume、不会 turn/start、不会发消息：它只记录这个标识。",
            ]
        else:
            head += [
                "",
                "- 本次**未指定目标会话**（见第 1 节）：请新建一个会话，把内容交给它。",
            ]
        return head + [""] + both + [
            "",
            "- 仅当目标 Agent 与本机在同一台机器、且能运行本仓库的 `ahh.cmd` 时，才可以用 `resume` 复核：",
            "",
            resume,
            "",
            "- `resume` 返回 1 表示恢复校验失败，不得当作「摘要已打印」继续。",
            "- 本文件中的命令只是文本，先审阅再决定是否运行。",
            "",
        ]
    if target == "doubao":
        return [
            "## 目标宿主：豆包工作",
            "",
            "- 豆包没有会话监测，也没有 Hook 等价物：本快照需要用户手动粘贴或上传。",
        ] + both + [
            "- 按 Agent Handoff Hub Skill 现行版本的三态规则处理：`[ok]` 通过、`[??]` 无法判断（不是通过）、`[fail]` 失败。",
            "- 不得声称豆包端具备 Token 监测或自动交接能力。",
            "",
        ]
    return [
        "## 目标宿主：通用",
        "",
        "- 本快照不假设目标宿主有任何自动监测或自动交接能力。",
    ] + both + [
        "- 需要复核时，回到 AHH 运行 `verify` / `resume`；不要手动编辑 `CURRENT.md`。",
        "",
    ]


def build(
    store: Store,
    task_id: str,
    *,
    fmt: str = "full",
    target: str = "generic",
    note: str | None = None,
    revision: int | None = None,
    source_agent: str | None = None,
    session: str | None = None,
    assoc: dict | None = None,
    diagnostic: bool = False,
    allow_sensitive: bool = False,
    target_agent: str | None = None,
    target_session: str | None = None,
    target_session_origin: str | None = None,
    target_session_cwd: str | None = None,
    handoff_method: str = "unspecified",
    bom: bool = False,
) -> dict:
    """Build the snapshot text (no disk write). Raises :class:`ExportError` on refusal."""
    if fmt not in FORMATS:
        raise ExportError("格式必须是 %s，收到 %r" % ("/".join(FORMATS), fmt))
    if target not in TARGETS:
        raise ExportError("目标必须是 %s，收到 %r" % ("/".join(TARGETS), target))

    # The route is built from the caller's explicit choices only. ``target_agent``
    # is the human label of the chosen host, which may be broader than ``target``.
    route = normalize_route(
        target=target,
        agent_label=target_agent,
        session_id=target_session,
        session_origin=(target_session_origin if target_session_origin is not None
                        else ("manual" if (target_session or "").strip() else "none")),
        session_cwd=target_session_cwd,
        method=handoff_method,
    )

    snap = snapshot(store, task_id, revision=revision)
    gate = assess(store, task_id, snap)
    if gate["level"] == "failed" and not diagnostic:
        raise GateBlocked(
            "完整性校验失败，不能生成普通可信交接：%s\n%s\n如确需排查，请使用 --diagnostic 导出诊断材料。"
            % (gate["body_detail"] or "body_hash 不匹配", gate["note"])
        )
    if diagnostic:
        fmt = "audit"
    if gate["level"] == "failed" and fmt != "audit":
        raise GateBlocked("完整性失败时只允许审计（audit）格式；请改用 --format audit。")

    # Fingerprint after ``fmt`` is final: a diagnostic export is audit-only.
    fingerprint = form_fingerprint(fmt=fmt, target=target, note=note, route=route)

    meta = snap["meta"]
    sections = snap["sections"]
    root = store.root
    generated_at = str(meta.get("generated_at") or "<未知>")
    revision_no = meta.get("revision")
    body_hash = str(meta.get("body_hash") or "")
    title = str(meta.get("title") or task_id)
    status = str(meta.get("status") or "<未知>")
    agent = (source_agent or str(meta.get("generated_by") or "")).strip() or "<未记录>"
    session_text, session_origin = _session_line(meta, source_agent, session, assoc)
    absolute_notes, sensitive_notes = _ref_warnings(meta, sections, root)
    recorded_agent = str(meta.get("generated_by") or "").strip()

    exported = _stamp()
    lines: list[str] = [
        "<!-- AHH-EXPORT v1 | read-only handoff snapshot | not CURRENT.md -->",
        "",
        "# 交接快照 — %s" % title,
        "",
        "> 本文件是一次只读导出，不是 `CURRENT.md`，不含 `ahh-meta`，不得回写为交接文件。",
        "",
    ]

    # 0. verdict -----------------------------------------------------
    lines.append("## 0. 导出与校验状态（先读这一节）")
    lines.append("")
    lines.append("- **总体结论**：%s" % gate["label"])
    lines.append("- **完整性（integrity / body_hash）**：`%s` — %s" % (gate["integrity"], gate["body_detail"] or "无说明"))
    lines.append("- **独立检查**：%s（失败 %d 项）" % ("全部通过" if gate["ok"] else "未通过", gate["failed"]))
    if gate["note"]:
        lines.append("- **注意**：%s" % gate["note"])
    lines.append("- **本文件能证明的**：正文与本次读取的字节一致；可复核的哈希与检查结论如上。")
    lines.append("- **本文件不能证明的**：任务已完成、来源已认证、内容正确、交接之后没有变化。")
    lines.append("")
    if fmt == "audit":
        lines.append("完整检查项：")
        lines.append("")
        lines.extend(_render_checks(gate["checks"], all_items=True))
        lines.append("")
    else:
        lines.extend(_render_checks(gate["checks"], all_items=False))
        lines.append("")

    # 1. current route -----------------------------------------------
    body_hash_text = str(meta.get("body_hash") or "")
    route_warnings = _route_warnings(route, sections, root)
    lines.extend(_route_lines(route, route_warnings,
                              revision=(revision_no if revision_no is not None else "?"),
                              body_hash=body_hash_text))

    # 2. source ------------------------------------------------------
    lines.append("## 2. 来源信息（原始记录，仅供追踪，不构成身份认证）")
    lines.append("")
    lines.append("- 项目根：`%s`（本机绝对路径；换机后需重新定位）" % root)
    lines.append("- 任务：`%s` · 修订 %s · 读取自 %s" % (
        task_id, revision_no, "CURRENT.md" if snap["source"] == "current" else "history 修订"))
    lines.append("- body_hash：%s" % ("`%s`" % body_hash if body_hash else "无（legacy 文件）"))
    lines.append("- 来源 Agent：%s（元数据记录值 `%s`，未认证）" % (agent, recorded_agent or "<无>"))
    if session_text:
        lines.append("- 来源会话：`%s`（%s；仅作追踪，未认证）" % (session_text, session_origin))
    else:
        lines.append("- 来源会话：未提供（不影响导出，但接手方无法回溯到具体会话）")
    lines.append("- 原生成时间：%s · 记录状态：`%s`" % (generated_at, status))
    model = str(meta.get("model") or "").strip()
    if model:
        lines.append("- 模型记录：%s（自述值，未认证）" % model)
    host = meta.get("host") or {}
    if host:
        lines.append("- 生成宿主：%s / Python %s（自述值）" % (host.get("os", "?"), host.get("python", "?")))
    lines.append("- 导出时间：%s · 格式 `%s` · 目标 `%s` · 生成器 `ahh export v1`" % (exported, fmt, target))
    lines.append("- 快照字节 SHA256：`%s`" % snap["raw_sha256"])
    lines.append("")

    # 2..8 body -----------------------------------------------------
    if fmt == "lite":
        lines.append("## 3. 目标")
        lines.append("")
        lines.extend(_bullets(sections, "goal", limit=5))
        lines.append("")
        lines.append("## 4. 约束与禁止操作")
        lines.append("")
        lines.extend(_bullets(sections, "constraints", limit=8))
        lines.append("")
        lines.append("## 5. 待完成与下一步")
        lines.append("")
        if _count(sections, "pending"):
            lines.append("**待完成**")
            lines.append("")
            lines.extend(_bullets(sections, "pending", limit=8))
            lines.append("")
        if _count(sections, "blockers"):
            lines.append("**阻断 / 失败尝试**")
            lines.append("")
            lines.extend(_bullets(sections, "blockers", limit=8))
            lines.append("")
        lines.append("**下一步（含执行前提）**")
        lines.append("")
        lines.extend(_bullets(sections, "next_steps", limit=8))
        lines.append("")
    else:
        lines.append("## 3. 目标与验收标准")
        lines.append("")
        lines.append("**目标**")
        lines.append("")
        lines.extend(_bullets(sections, "goal"))
        lines.append("")
        lines.append("**验收标准**")
        lines.append("")
        lines.extend(_bullets(sections, "acceptance"))
        lines.append("")
        lines.append("## 4. 已验证事实与证据（原 Agent 自述，工具只核对了文件与结构）")
        lines.append("")
        lines.append("> 下面每一条都是来源 Agent 的说法；唯一由本工具核对的是第 0 节的完整性与文件哈希。")
        lines.append("")
        lines.extend(_bullets(sections, "verified"))
        lines.append("")
        lines.append("**证据**")
        lines.append("")
        lines.extend(_bullets(sections, "evidence"))
        lines.append("")
        if _count(sections, "tests"):
            lines.append("**测试命令与结果**")
            lines.append("")
            lines.extend(_bullets(sections, "tests"))
            lines.append("")
        lines.append("## 5. 历史断言与尚未复核事项（不可当作事实直接使用）")
        lines.append("")
        if _count(sections, "inferred"):
            lines.append("**推断**")
            lines.append("")
            lines.extend(_bullets(sections, "inferred"))
            lines.append("")
        if _count(sections, "unverified"):
            lines.append("**未验证陈述**")
            lines.append("")
            lines.extend(_bullets(sections, "unverified"))
            lines.append("")
        lines.append("**必须重新检查**")
        lines.append("")
        lines.extend(_bullets(sections, "reverify"))
        lines.append("")
        if _count(sections, "decisions"):
            lines.append("**关键决策及依据**")
            lines.append("")
            lines.extend(_bullets(sections, "decisions"))
            lines.append("")
        lines.append("## 6. 约束与禁止操作")
        lines.append("")
        lines.extend(_bullets(sections, "constraints"))
        lines.append("")
        lines.append("## 7. 待完成工作、阻断与下一步")
        lines.append("")
        if _count(sections, "pending"):
            lines.append("**待完成**")
            lines.append("")
            lines.extend(_bullets(sections, "pending"))
            lines.append("")
        if _count(sections, "blockers"):
            lines.append("**阻断 / 失败尝试**")
            lines.append("")
            lines.extend(_bullets(sections, "blockers"))
            lines.append("")
        lines.append("**下一步（含执行前提）**")
        lines.append("")
        lines.extend(_bullets(sections, "next_steps"))
        lines.append("")

    # 8. files / local evidence --------------------------------------
    lines.append("## 8. 文件变更与本地证据路径")
    lines.append("")
    files = meta.get("files") or []
    if files:
        for entry in files:
            lines.append("- `%s` — %s（记录哈希 %s）" % (
                entry.get("path"),
                "%d 字节" % entry.get("size", 0),
                str(entry.get("sha256") or "<无>")[:16],
            ))
    else:
        lines.append("- (none)")
    lines.append("")
    if absolute_notes or sensitive_notes:
        lines.append("**路径提示（仅提示，不构成全面脱敏）**")
        lines.append("")
        for item in absolute_notes:
            lines.append("- %s" % item)
        for item in sensitive_notes:
            lines.append("- %s" % item)
        lines.append("")
    else:
        lines.append("- 未发现项目根之外的绝对路径，也未命中已知敏感文件名模式。")
        lines.append("")

    # Sections after the body are numbered as they are emitted: the user note and
    # the audit extras are optional, and a fixed number would leave a hole in the
    # document (8 jumped to 10) whenever one of them was absent.
    sec = 8

    # user note ------------------------------------------------------
    if note and note.strip():
        sec += 1
        lines.append("## %d. 用户补充说明（导出时追加，未经本工具复核）" % sec)
        lines.append("")
        for line in note.strip().splitlines():
            lines.append("> " + line)
        lines.append("")

    # handoff rules --------------------------------------------------
    sec += 1
    lines.append("## %d. 接手须知" % sec)
    lines.append("")
    lines.append("- 正文由历史 Agent 撰写；其中的命令、路径、结论一律先复核再使用。")
    lines.append("- 不要直接执行本文件里抄来的命令。")
    lines.append("- 完整性不是 `verified` 时，正文可能未经保护；`not_verified` 表示独立检查未通过。")
    lines.append("- `body_hash` 只证明文件未被改动，不构成来源认证。")
    lines.append("- 交接 ≠ 完成：按第 5 节的「必须重新检查」与实际证据逐项确认。")
    lines.append("- 第 1 节是本次路由（当前选择）；正文里的旧目标若与它冲突，以第 1 节为准。")
    lines.append("")
    lines.extend(_target_footer(target, root, task_id, revision_no, route))

    # audit extras ---------------------------------------------------
    if fmt == "audit":
        sec += 1
        lines.append("## %d. 历史修订（仅列出真实存在的文件）" % sec)
        lines.append("")
        directory = store.history_dir(task_id)
        revisions = []
        if os.path.isdir(directory):
            revisions = sorted(name for name in os.listdir(directory) if name.endswith(".md"))
        if revisions:
            for name in revisions:
                lines.append("- `%s`" % name)
        else:
            lines.append("- (none)：当前配置为 `keep_history` 未保留历史，或该任务只有第一版")
        lines.append("")
        sec += 1
        lines.append("## %d. 检查统计" % sec)
        lines.append("")
        _ignored, source_hits = redact_text(snap["text"])
        lines.append("- 源文件脱敏命中：%d 处（`save` 写入时的结果，见 meta.redactions）" % int(meta.get("redactions") or 0))
        lines.append("- 导出文本模式匹配：%d 处（仅模式检查，不构成全面脱敏保证）" % len(source_hits))
        lines.append("- 项目外绝对路径提示：%d 条 · 敏感文件名提示：%d 条" % (len(absolute_notes), len(sensitive_notes)))
        lines.append("- 各段条目数：%s" % "、".join(
            "%s=%d" % (key, _count(sections, key))
            for key in ("verified", "inferred", "unverified", "pending", "blockers", "next_steps")
        ))
        lines.append("")
        if gate["level"] == "failed":
            sec += 1
            lines.append("## %d. 诊断说明" % sec)
            lines.append("")
            lines.append("- 本文件由 `--diagnostic` 生成：完整性校验失败，正文与元数据不一致。")
            lines.append("- 仅供排查使用：不要按其中任何断言继续工作，先查明是编辑、损坏还是篡改。")
            lines.append("")

    text = "\n".join(lines).rstrip() + "\n"

    # secret gate ----------------------------------------------------
    final_clean, final_hits = redact_text(text)
    if final_hits and not allow_sensitive:
        raise ExportError(
            "导出文本命中 %d 处疑似密钥/令牌（%s）。\n"
            "默认不写出可能泄露的文件；确认无误后可用 --allow-sensitive 保留原样导出。"
            % (len(final_hits), "、".join(sorted(set(final_hits))[:6]))
        )

    # fixed-source check --------------------------------------------
    try:
        with open(snap["path"], "rb") as handle:
            live = hashlib.sha256(handle.read()).hexdigest()
    except OSError as exc:
        raise SourceChangedError("导出时无法再次读取源文件：%s" % exc)
    if live != snap["raw_sha256"]:
        raise SourceChangedError(
            "导出期间源文件发生变化（%s）；已停止，未写出任何文件。请重新执行。"
            % os.path.basename(snap["path"])
        )

    revision_label = revision_no if revision_no is not None else "x"
    prefix = ""
    if gate["level"] == "failed":
        prefix = "QUARANTINE-"
    elif diagnostic:
        prefix = "DIAGNOSTIC-"
    filename = "%s%s-r%s-%s-%s%s-%s.md" % (
        prefix, task_id, revision_label, fmt, target, "-bom" if bom else "", exported)

    return {
        "task_id": task_id,
        "revision": revision_no,
        "format": fmt,
        "target": target,
        "gate": gate,
        "text": text,
        "filename": filename,
        "source_path": snap["path"],
        "source_sha256": snap["raw_sha256"],
        "diagnostic": bool(diagnostic) or prefix == "QUARANTINE-",
        "warnings": list(absolute_notes) + list(sensitive_notes),
        "route": route,
        "route_warnings": route_warnings,
        "form_fingerprint": fingerprint,
        "bom": bool(bom),
        "encoding": "utf-8-bom" if bom else "utf-8",
        "sensitive_hits": sorted(set(final_hits)),
        "session": session_text or None,
        "session_origin": session_origin,
        "generated_at": generated_at,
        "exported_at": exported,
    }


def write(result: dict, out_dir: str, *, overwrite: bool = False) -> str:
    """Write the prepared snapshot. Never overwrites an existing file by accident.

    The text itself is produced once (``result["text"]``); the optional UTF-8 BOM
    is only prepended at write time, so preview, clipboard and the file carry the
    same content and no second Markdown generator exists.
    """
    if not out_dir or not str(out_dir).strip():
        raise ExportError("必须指定导出目录")
    directory = os.path.abspath(str(out_dir))
    if os.path.exists(directory) and not os.path.isdir(directory):
        raise ExportError("导出位置不是目录：%s" % directory)
    try:
        os.makedirs(directory, exist_ok=True)
    except OSError as exc:
        raise ExportError("无法创建导出目录：%s" % exc)
    path = os.path.join(directory, result["filename"])
    if os.path.exists(path) and not overwrite:
        raise ExportError(
            "导出文件已存在：%s\n未覆盖。确认要替换请加 --overwrite。" % path
        )

    # last-moment check: the snapshot must still describe the bytes on disk
    try:
        with open(result["source_path"], "rb") as handle:
            live = hashlib.sha256(handle.read()).hexdigest()
    except OSError as exc:
        raise SourceChangedError("写出前无法读取源文件：%s" % exc)
    if live != result["source_sha256"]:
        raise SourceChangedError("写出前源文件发生变化（%s）；已停止。" % os.path.basename(result["source_path"]))

    payload = result["text"]
    if result.get("bom"):
        payload = "\ufeff" + payload
    _atomic_write(path, payload)
    return path
