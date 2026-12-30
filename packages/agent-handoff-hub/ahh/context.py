"""Context-capacity status for one *selected* session, as the UI must show it.

Why this module exists
----------------------
``ahh.pressure`` already evaluates a measurement, and ``ahh.adapters.codex``
already reads the native number. What was missing is the step between them:
given the *person's current choice* in the window (source agent + source session),
produce one status that is (a) about that session and no other, (b) honest about
freshness, and (c) impossible to confuse with an estimate.

Hard rules encoded here (they are the reason this is a separate module rather
than a few lines in the Tk file):

* One session id in, that session's numbers out. A typed id is resolved by exact
  rollout-file-name match only; there is no "newest file" fallback anywhere, so a
  neighbouring session's numbers can never be shown.
* The rollout's own ``session_meta.cwd`` must match the open project, otherwise
  the status is UNKNOWN. A session from another project is never shown as "the
  current session".
* ``<project>/.handoff/.state/last-check.json`` is deliberately *not* read: it is
  one project-wide value written by the last hook that happened to fire, so using
  it here would be exactly the "project's last observation passed off as this
  session's current value" the UI must not do.
* A stale sample (compaction/rollback newer than it) or a very old one keeps its
  raw numbers for display but never claims a tier, and never fires an alert.
* No threshold evaluation without usable data; no model call; no file written;
  no hook, latch file or host config touched. This module is a pure read.

Alert de-duplication lives in ``AlertLatch``: memory-only, keyed by session, so
the window's warnings never consume the host hook's own latch and never survive
a project switch by accident.
"""

from __future__ import annotations

import datetime
import os
import time

from . import pressure
from .adapters import codex

AGENT_LABELS = {"codex": "Codex", "doubao": "豆包", "dsh": "DSH", "manual": "手动"}
KNOWN_AGENTS = tuple(AGENT_LABELS)

#: A sample younger than this is shown as current; older is labelled with its age.
FRESH_MAX_SECONDS = 600

#: Older than this the sample is shown as expired and cannot raise a tier.
#: Six hours is not a measurement constant, it is a display honesty threshold: a
#: session that has run no model call for that long has almost certainly changed.
EXPIRED_AFTER_SECONDS = 6 * 3600

TIER_ACTIONS = {
    pressure.TIER_OK: "",
    pressure.TIER_WARN: (
        "已达 65%：可以继续，但请现在保存进度（把还没写进文件的关键结论落盘）。"
    ),
    pressure.TIER_HANDOFF: (
        "已达 75%：建议现在准备交接——点「生成交接写作指令」交给原 Agent，"
        "由它写 CURRENT.md 并 verify。"
    ),
    pressure.TIER_PROTECT: (
        "已达 85%：紧急提醒——先把现场保存成交接并核验（verify 通过），再决定是否换会话；"
        "不要带着未保存的结论继续扩大工作。"
    ),
}

BOUNDARY = "AHH 只做读取：不会自动保存交接、不会向 Codex 发消息、不会启动模型。"


def agent_key(value) -> str:
    """Map a UI label or code to the protocol code. Unknown values stay as typed."""
    text = str(value or "").strip()
    lowered = text.lower()
    if lowered in AGENT_LABELS:
        return lowered
    for code, label in AGENT_LABELS.items():
        if text == label:
            return code
    return lowered


def _parse_time(value) -> float | None:
    """Epoch seconds for an ISO-8601 token sample timestamp, or None.

    Only the shapes a host actually writes are accepted: a trailing ``Z``, an
    explicit offset, or epoch seconds. Anything else is "unknown", never "now".
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        try:
            return float(int(text))
        except ValueError:
            return None
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        moment = datetime.datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.timestamp()


def _local_time(value) -> str:
    """A sample timestamp in local time, or the raw text when it cannot be parsed."""
    moment = _parse_time(value)
    if moment is None:
        return str(value or "?")
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(moment))


def format_tokens(value) -> str:
    if isinstance(value, bool) or not isinstance(value, int):
        return "?"
    return "{:,}".format(value)


def _percent(tokens, window) -> float | None:
    if not isinstance(tokens, int) or isinstance(tokens, bool) or not isinstance(window, int) or window <= 0:
        return None
    return round(float(tokens) / float(window) * 100, 1)


def _unavailable(reason, *, agent=None, session_id="", headline: str | None = None, **extra) -> dict:
    code = agent_key(agent) if agent else ""
    label = AGENT_LABELS.get(code) or (str(agent) if agent else "未选择")
    note = headline or "尚未取得当前会话的原生数据"
    result = {
        "available": False,
        "agent": label,
        "agent_code": code,
        "session_id": str(session_id or ""),
        "session_short": str(session_id or "")[:8],
        "tokens": None,
        "window": None,
        "percent": None,
        "tier": pressure.TIER_UNKNOWN,
        "tier_name": pressure.TIER_NAMES[pressure.TIER_UNKNOWN],
        "source": pressure.SOURCE_UNKNOWN,
        "window_source": None,
        "confidence": "unknown",
        "measured_at": None,
        "age_seconds": None,
        "freshness": "none",
        "freshness_text": "",
        "alert_eligible": False,
        "thresholds": None,
        "reason": reason,
        "line": "上下文占用：未知（%s）" % note,
        "detail": reason,
        "action": "",
        "model": None,
    }
    result.update(extra)
    return result


def resolve(
    config,
    *,
    agent,
    session_id,
    project_root: str = "",
    session_title: str = "",
    session_updated_at: str = "",
    home: str | None = None,
    now: float | None = None,
) -> dict:
    """Status for exactly one (agent, session) pair.

    Never raises for a missing/broken sample: monitoring failures are data
    (UNKNOWN with a reason), because the window must keep working when Codex is
    not running or the session has no rollout yet.
    """
    key = agent_key(agent)
    sid = str(session_id or "").strip()
    if key != "codex":
        label = AGENT_LABELS.get(key, key or "未选择")
        return _unavailable(
            "%s 没有会话级上下文数据：本工具不会用消息条数或项目总量推算百分比。"
            % label, agent=key, session_id=sid, headline="该 Agent 没有会话级数据")
    if not sid:
        return _unavailable(
            "尚未选择来源会话。请先在「请求原 Agent 撰写」页读取会话列表并选中当前会话。",
            agent=key, session_id="", headline="尚未选择来源会话")

    measured = codex.measure(config, session_id=sid, home=home)
    tokens = measured.get("tokens")
    window = measured.get("window")
    if tokens is None:
        return _unavailable(
            "该会话目前没有可读取的原生 token 样本（%s）。AHH 不会用消息条数推算百分比。"
            % _reason_text(measured.get("reason")),
            agent=key, session_id=sid, model=measured.get("model"),
            headline="该会话没有可用的 token 样本")
    if window is None:
        return _unavailable(
            "取得了 token 数（%s），但没有该模型的上下文窗口容量；无法计算占用比例。"
            % format_tokens(tokens),
            agent=key, session_id=sid, model=measured.get("model"), tokens=tokens,
            headline="缺少上下文窗口容量")

    rollout = measured.get("rollout")
    if project_root and rollout:
        owner = codex.rollout_cwd(rollout)
        if owner and _different_path(owner, project_root):
            return _unavailable(
                "该会话记录的工作目录是 %s，与本项目（%s）不一致：不显示它的占用，"
                "以免把另一个项目的数据当成本会话。" % (owner, project_root),
                agent=key, session_id=sid, model=measured.get("model"),
                headline="该会话不属于本项目")

    try:
        evaluated = pressure.evaluate(
            tokens,
            window,
            config,
            model=measured.get("model"),
            source=measured.get("source", pressure.SOURCE_UNKNOWN),
            turn_total=(measured.get("usage") or {}).get("turn_total"),
            thread_total=(measured.get("usage") or {}).get("thread_total"),
            measured_at=measured.get("measured_at"),
            window_source=measured.get("window_source"),
            stale_reason=measured.get("stale_reason"),
            occupancy_kind=measured.get("occupancy_kind"),
        )
    except pressure.CumulativeTokenError:
        return _unavailable(
            "测得的值等于累计用量，无法区分「当前上下文」与「累计消耗」：拒绝据此预警。",
            agent=key, session_id=sid, model=measured.get("model"),
            headline="测量值不可用于预警")

    moment = time.time() if now is None else float(now)
    measured_epoch = _parse_time(measured.get("measured_at"))
    age = None if measured_epoch is None else max(0, int(moment - measured_epoch))

    stale = bool(measured.get("stale"))
    if stale:
        freshness = "stale"
    elif age is None:
        freshness = "unknown_age"
    elif age <= FRESH_MAX_SECONDS:
        freshness = "fresh"
    elif age <= EXPIRED_AFTER_SECONDS:
        freshness = "lagging"
    else:
        freshness = "expired"

    usable = freshness in ("fresh", "lagging")
    tier = evaluated["tier"] if usable else pressure.TIER_UNKNOWN
    tier_name = pressure.TIER_NAMES[tier]
    percent = evaluated["percent"] if usable else _percent(tokens, window)
    ratio = evaluated["ratio"] if usable else (
        float(tokens) / float(window) if isinstance(tokens, int) and window else None)

    thresholds = evaluated.get("thresholds") or config.thresholds_for(measured.get("model"))
    # Computed by branch, not by dict lookup: a dict literal would evaluate every
    # entry eagerly and format an age of None in the branches it does not use.
    if freshness == "fresh":
        freshness_text = "最新（%s 分钟前）" % max(0, age // 60)
    elif freshness == "lagging":
        freshness_text = "可能已落后（样本来自 %s 分钟前）" % max(1, age // 60)
    elif freshness == "expired":
        freshness_text = "已过期（样本来自 %s 小时前，超过 %d 小时不再预警）" % (
            max(1, age // 3600), EXPIRED_AFTER_SECONDS // 3600)
    elif freshness == "stale":
        freshness_text = "已过期（该样本早于一次压缩/回滚，已失效）"
    else:
        freshness_text = "样本时间未知"

    suffix = ""
    if freshness == "lagging":
        suffix = "（可能已落后）"
    elif freshness == "stale":
        suffix = "（已过期：压缩/回滚后失效）"
    elif freshness == "expired":
        suffix = "（已过期，仅供参考）"

    if usable:
        head = "%s · %s / %s tokens · %s%% · 阈值 %s（%s）" % (
            AGENT_LABELS.get(key, key),
            format_tokens(tokens),
            format_tokens(window),
            ("%.1f" % percent) if percent is not None else "?",
            tier_name,
            _threshold_hint(tier, thresholds),
        )
    else:
        head = "%s · %s / %s tokens · %s%%（历史样本，不评估阈值）" % (
            AGENT_LABELS.get(key, key),
            format_tokens(tokens),
            format_tokens(window),
            ("%.1f" % percent) if percent is not None else "?",
        )
    line = head + suffix

    details = ["来源会话 %s" % (sid[:8] + "…" if len(sid) > 8 else sid)]
    if session_title:
        details.append("标题「%s」" % session_title)
    if session_updated_at:
        details.append("会话最近活动 %s" % _activity_text(session_updated_at))
    details.append("样本时间 %s（本地）" % _local_time(measured.get("measured_at")))
    details.append("窗口来源 %s%s" % (
        {"native": "原生", "config": "配置（非原生）", "cache": "模型缓存（非原生）"}.get(
            measured.get("window_source") or "", "未知"),
        "，模型 %s" % measured.get("model") if measured.get("model") else ""))
    detail = " · ".join(details) + " · " + freshness_text

    if freshness == "stale":
        reason = "样本早于一次压缩或回滚：占用已不可信，等下一次模型调用后再刷新。阈值评估已暂停。"
    elif freshness == "expired":
        reason = "样本已超过 %d 小时：这是历史值，不代表当前占用；阈值评估已暂停。" % (
            EXPIRED_AFTER_SECONDS // 3600)
    elif freshness == "lagging":
        reason = "数据尚未过期，但样本之后的新输入没有计入；比例可能偏低。"
    else:
        reason = ""

    action = TIER_ACTIONS.get(tier, "") if usable else ""
    return {
        "available": True,
        "agent": AGENT_LABELS.get(key, key),
        "agent_code": key,
        "session_id": sid,
        "session_short": sid[:8],
        "tokens": tokens,
        "window": window,
        "percent": percent,
        "ratio": ratio,
        "tier": tier,
        "tier_name": tier_name,
        "source": evaluated.get("source"),
        "window_source": measured.get("window_source"),
        "confidence": measured.get("confidence"),
        "measured_at": measured.get("measured_at"),
        "age_seconds": age,
        "freshness": freshness,
        "freshness_text": freshness_text,
        "alert_eligible": usable and tier >= pressure.TIER_WARN,
        "thresholds": thresholds,
        "model": measured.get("model"),
        "reason": reason,
        "line": line,
        "detail": detail,
        "action": action,
    }


_REASON_TEXT = {
    "no rollout file for this session": "找不到该会话的 rollout 文件",
    "no token sample in the rollout tail": "rollout 里还没有 token_count 记录",
    "explicit rollout path is not a regular file": "指定的 rollout 不是文件",
    "session_id is empty": "会话标识为空",
}


def _reason_text(reason) -> str:
    """The adapter's reason, in the window's language where it is a known one."""
    text = str(reason or "").strip()
    if not text:
        return "rollout 里还没有 token_count 记录"
    return _REASON_TEXT.get(text, text)


def _different_path(left, right) -> bool:
    if not left or not right:
        return False
    return os.path.normcase(os.path.abspath(str(left))) != os.path.normcase(os.path.abspath(str(right)))


def _activity_text(value) -> str:
    """Local time for the session's ``updatedAt`` (epoch seconds or ISO)."""
    moment = _parse_time(value)
    if moment is None:
        return str(value or "?")
    return time.strftime("%m-%d %H:%M", time.localtime(moment))


def _threshold_hint(tier: int, thresholds: dict | None) -> str:
    if not thresholds:
        return "阈值未知"
    warn = int(round(float(thresholds["warn"]) * 100))
    handoff = int(round(float(thresholds["handoff"]) * 100))
    protect = int(round(float(thresholds["protect"]) * 100))
    if tier == pressure.TIER_OK:
        return "<%d%%" % warn
    if tier == pressure.TIER_WARN:
        return "≥%d%%" % warn
    if tier == pressure.TIER_HANDOFF:
        return "≥%d%%" % handoff
    if tier == pressure.TIER_PROTECT:
        return "≥%d%%" % protect
    return "不评估"


def failure(reason, *, agent=None) -> dict:
    """A status for "monitoring itself broke" — same shape as ``resolve()``.

    Kept separate so the window can report a read failure without pretending it
    was a measurement, and without reaching into this module's privates.
    """
    return _unavailable(
        "监测失败：%s（未取得数据；导出与交接判定不受影响）" % reason,
        agent=agent, headline="监测失败")


def unavailable_line(reason: str) -> str:
    """The exact sentence the window shows when nothing could be measured."""
    return "上下文占用：未知（%s）" % (reason or "尚未取得当前会话的原生数据")


class AlertLatch:
    """Memory-only, per-session tier latch for the window.

    Deliberately *not* ``pressure.Latch``: that one persists next to the handoff
    root and is shared with the host hook, so consuming it here would silence the
    model's own reminder. This one dies with the window, which is the correct
    lifetime for a UI popup.
    """

    def __init__(self, reset_below: float = 0.55):
        self.reset_below = float(reset_below)
        self._armed: dict[str, int] = {}

    @staticmethod
    def key_for(agent: str, session_id: str) -> str:
        return "%s|%s" % (agent_key(agent) or "?", str(session_id or "").strip())

    def armed(self, key: str) -> int:
        return int(self._armed.get(key, pressure.TIER_OK))

    def reset(self, key: str | None = None) -> None:
        if key is None:
            self._armed.clear()
        else:
            self._armed.pop(key, None)

    def consider(self, key: str, result: dict) -> bool:
        """True only when this session newly reaches a tier worth announcing."""
        tier = int(result.get("tier") or 0)
        ratio = result.get("ratio")
        # A drop disarms first, even though an OK/UNKNOWN result is not itself
        # alert-worthy: after a compaction the next 65% is genuinely new news.
        if ratio is not None and ratio >= 0 and float(ratio) < self.reset_below:
            self._armed[key] = pressure.TIER_OK
            return False
        if tier <= pressure.TIER_OK:
            self._armed[key] = pressure.TIER_OK
            return False
        if tier not in (pressure.TIER_WARN, pressure.TIER_HANDOFF, pressure.TIER_PROTECT):
            # TIER_UNKNOWN is the largest number, not "the worst tier": never alert.
            return False
        if not result.get("available") or not result.get("alert_eligible"):
            return False
        if tier <= self.armed(key):
            return False
        self._armed[key] = tier
        return True


def tier_message(result: dict, *, task_id: str | None = None) -> str:
    """The popup text for one tier. No claim of delivery, saving or model action."""
    tier = int(result.get("tier") or 0)
    head = {
        pressure.TIER_WARN: "上下文占用已达 65%（提醒保存进度）",
        pressure.TIER_HANDOFF: "上下文占用已达 75%（建议准备交接）",
        pressure.TIER_PROTECT: "上下文占用已达 85%（紧急：保存并核验交接）",
    }.get(tier, "上下文占用提醒")
    lines = [
        head,
        "",
        result.get("line") or "",
        result.get("detail") or "",
    ]
    if result.get("freshness") == "lagging":
        lines.append("注意：%s" % result.get("reason", ""))
    lines.append("")
    lines.append(result.get("action") or "")
    if task_id:
        lines.append("当前任务：%s（交接写入 .handoff/%s/CURRENT.md，需 verify 通过）" % (task_id, task_id))
    lines.append("")
    lines.append(BOUNDARY)
    return "\n".join(line for line in lines if line is not None).strip()
