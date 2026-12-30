"""Context pressure evaluation, threshold tiers and reminder de-duplication.

Hard rules encoded here:

* Occupancy is the *current request/context size*, never cumulative billed tokens.
  A cumulative total is rejected explicitly (see ``CumulativeTokenError``).
* A missing window or a missing measurement yields UNKNOWN, never a guess.
* An estimate is reported as ESTIMATED, never as a native figure.
* The model's self-report is not an input at all: no field accepts it.
* The same tier never re-notifies until the tier rises or the pressure drops
  below ``latch.reset_below`` (which is what a compaction/clear looks like).
"""

from __future__ import annotations

import hashlib
import json
import os
import time

TIER_OK = 0
TIER_WARN = 1
TIER_HANDOFF = 2
TIER_PROTECT = 3
TIER_UNKNOWN = 4

TIER_NAMES = {
    TIER_OK: "OK",
    TIER_WARN: "WARN",
    TIER_HANDOFF: "HANDOFF",
    TIER_PROTECT: "PROTECT",
    TIER_UNKNOWN: "UNKNOWN",
}

SOURCE_NATIVE = "native"
SOURCE_ESTIMATED = "ESTIMATED"
SOURCE_UNKNOWN = "UNKNOWN"

# Provenance marker for occupancy parsed from a per-call sample
# (``last_token_usage`` / ``token_usage_record.usage``). Only with this marker
# may occupancy legitimately equal a cumulative total, which happens exactly
# when the session has made one model call so far.
OCCUPANCY_LAST_CALL = "last_call"

_NOTICES = {
    TIER_WARN: (
        "[AHH][WARN] 上下文占用约 {pct}%（{source}）。可以继续当前工作，但请不要再引入"
        "大规模新工作；如任务还剩多个阶段，提前规划检查点。"
    ),
    TIER_HANDOFF: (
        "[AHH][HANDOFF] 上下文占用约 {pct}%（{source}），已进入建议交接区间。"
        "请现在生成或更新交接文件：{cli} save --task <任务ID> --input -"
        "（写入 <项目>/.handoff/<任务ID>/CURRENT.md），然后继续收尾，不要开新分支。"
    ),
    TIER_PROTECT: (
        "[AHH][PROTECT] 上下文占用约 {pct}%（{source}），进入保护区间。"
        "优先完成现场保存，不再扩展非必要的新工作：先 save 交接检查点，"
        "再向用户说明剩余工作，由用户决定是否开新会话继续。"
    ),
}


class CumulativeTokenError(ValueError):
    """Raised when a cumulative billing total is passed off as current occupancy."""


def check_not_cumulative(tokens: int, *, turn_total: int | None = None, thread_total: int | None = None) -> None:
    """Refuse a value that is *above* a cumulative billing total.

    Occupancy can never exceed the cumulative total of the same thread, so this
    inequality is impossible data and raises. Equality is a different case: a
    thread with exactly one model call legitimately has occupancy == total, so
    ``evaluate`` degrades it to UNKNOWN instead of raising (see
    ``_equals_cumulative``).
    """
    if tokens is None:
        return
    for label, total in (("turn", turn_total), ("thread", thread_total)):
        if total is not None and tokens > total > 0:
            raise CumulativeTokenError(
                "%s token total (%s) must not be used as current context occupancy" % (label, total)
            )


def _equals_cumulative(tokens, turn_total, thread_total) -> str | None:
    """The total label when occupancy equals a cumulative total, else None."""
    if tokens is None:
        return None
    for label, total in (("turn", turn_total), ("thread", thread_total)):
        if total is not None and tokens == total > 0:
            return label
    return None


def _invalid_tokens(tokens) -> bool:
    """True when a token count cannot be a real occupancy value."""
    if tokens is None:
        return False
    if isinstance(tokens, bool) or not isinstance(tokens, int):
        return True
    return tokens < 0


def _unknown(**fields) -> dict:
    base = {
        "tier": TIER_UNKNOWN,
        "tier_name": TIER_NAMES[TIER_UNKNOWN],
        "ratio": None,
        "percent": None,
        "source": SOURCE_UNKNOWN,
        "model": None,
        "window": None,
        "tokens": None,
        "thresholds": None,
        "measured_at": None,
        "window_source": None,
        "stale": False,
        "anomaly": False,
    }
    base.update(fields)
    return base


def evaluate(
    tokens: int | None,
    window: int | None,
    config,
    *,
    model: str | None = None,
    source: str = SOURCE_NATIVE,
    turn_total: int | None = None,
    thread_total: int | None = None,
    measured_at: str | None = None,
    window_source: str | None = None,
    stale_reason: str | None = None,
    occupancy_kind: str | None = None,
) -> dict:
    """Return a pressure snapshot: tier, ratio, source, notice text.

    A stale sample (compacted or rolled back after it was taken) and an
    impossible measurement (negative tokens, tokens above the window) both
    degrade to UNKNOWN with an explicit reason. Neither ever fires a high-tier
    reminder: an alarm built on a doubtful number is worse than no alarm.

    ``occupancy_kind`` is the provenance of ``tokens``. Only
    ``OCCUPANCY_LAST_CALL`` — the adapter's proof that the number was parsed
    from a single call's ``last_token_usage``/``usage`` — lets occupancy equal a
    cumulative total without suspicion; that equality is the normal shape of a
    session's first call. Without the marker, equality stays UNKNOWN, so a
    cumulative total handed in by any other route is still refused.
    """
    thresholds = config.thresholds_for(model)
    if tokens is not None and not _invalid_tokens(tokens):
        check_not_cumulative(tokens, turn_total=turn_total, thread_total=thread_total)
    common = {"model": model, "measured_at": measured_at, "window_source": window_source}
    if _invalid_tokens(tokens):
        return _unknown(
            tokens=tokens,
            window=window,
            anomaly=True,
            notice="[AHH][UNKNOWN] 测量数据异常（token 计数不是有效的非负整数），已拒绝据此预警。",
            **common
        )
    equal = _equals_cumulative(tokens, turn_total, thread_total)
    if equal and occupancy_kind != OCCUPANCY_LAST_CALL:
        return _unknown(
            tokens=tokens,
            window=window,
            anomaly=True,
            notice="[AHH][UNKNOWN] 测量数据异常（占用等于%s累计用量，无法区分当前上下文与累计消耗），"
                   "已拒绝据此预警。" % ("本轮" if equal == "turn" else "线程"),
            **common
        )
    if stale_reason:
        return _unknown(
            tokens=tokens,
            window=window,
            stale=True,
            notice="[AHH][STALE] %s；在取得后续可信计数前不评估占用，请以任务节点检查点为准。" % stale_reason,
            **common
        )
    if tokens is not None and window and tokens > window:
        return _unknown(
            tokens=tokens,
            window=window,
            anomaly=True,
            notice="[AHH][UNKNOWN] 测量数据异常（占用 %s 超过窗口 %s），已拒绝据此预警。" % (tokens, window),
            **common
        )
    if tokens is None or not window or window <= 0 or source == SOURCE_UNKNOWN:
        return _unknown(
            tokens=tokens,
            window=window,
            notice="[AHH][UNKNOWN] 宿主未提供可用的上下文占用数据；请改用任务节点检查点（Skill 手动模式）。",
            **common
        )
    ratio = float(tokens) / float(window)
    tier = TIER_OK
    if ratio >= thresholds["protect"]:
        tier = TIER_PROTECT
    elif ratio >= thresholds["handoff"]:
        tier = TIER_HANDOFF
    elif ratio >= thresholds["warn"]:
        tier = TIER_WARN
    percent = round(ratio * 100, 1)
    notice = ""
    if tier in _NOTICES:
        cli = getattr(config, "cli_command", None) or "python -m ahh"
        notice = _NOTICES[tier].format(pct=percent, source=source, cli=cli)
    return {
        "tier": tier,
        "tier_name": TIER_NAMES[tier],
        "ratio": ratio,
        "percent": percent,
        "source": source,
        "model": model,
        "window": window,
        "tokens": tokens,
        "thresholds": thresholds,
        "notice": notice,
        "measured_at": measured_at,
        "window_source": window_source,
        "stale": False,
        "anomaly": False,
    }


def _state_key(session: str | None) -> str:
    raw = (session or "default").strip()
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return "pressure-%s.json" % digest


class Latch:
    """Per-session reminder latch persisted next to the handoff root.

    File state (not process memory) so a new hook invocation still knows the
    previous tier was already announced.
    """

    def __init__(self, state_dir: str, session: str | None = None, config=None):
        self.state_dir = state_dir
        self.path = os.path.join(state_dir, _state_key(session))
        self.reset_below = float(config.reset_below) if config is not None else 0.55

    def read(self) -> dict:
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {"armed": TIER_OK, "updated_at": None}

    def write(self, state: dict) -> None:
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = "%s.tmp-%d" % (self.path, os.getpid())
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(state, handle, ensure_ascii=False, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def consider(self, result: dict, *, persist: bool = True) -> bool:
        """Return True when this tier has not been announced yet."""
        state = self.read()
        tier = result["tier"]
        ratio = result["ratio"]
        if tier == TIER_UNKNOWN:
            return False
        if tier == TIER_OK or (ratio is not None and ratio < self.reset_below):
            if state.get("armed", 0) != TIER_OK:
                state = {"armed": TIER_OK, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
                if persist:
                    self.write(state)
            return False
        if tier <= int(state.get("armed", 0)):
            return False
        state = {
            "armed": tier,
            "ratio": ratio,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        if persist:
            self.write(state)
        return True
