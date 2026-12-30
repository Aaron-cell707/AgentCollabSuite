"""Codex adapter: native occupancy from the session rollout, plus hook handlers.

Measurement source (verified on this machine against a real rollout file):
``$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`` records, once per model call,
a ``token_usage_record`` followed by an ``event_msg``/``token_count`` carrying
``info.last_token_usage`` **and** ``info.model_context_window``.

Occupancy is the **last model call** only::

    occupancy = usage.input_tokens + usage.output_tokens

``cached_input_tokens`` and ``reasoning_output_tokens`` are already contained in
input/output, so they are never added a second time. ``turn_token_usage`` and
``thread_token_usage`` are cumulative billing totals (they grow with every call)
and are never used as occupancy; ``pressure.CumulativeTokenError`` enforces that.

The context window is taken from the same event's native
``info.model_context_window``. An AHH config entry or Codex's
``models_cache.json`` is only a fallback and is reported as
``window_source="config"/"cache"`` -- never as native.

Session targeting is exact: the hook payload's ``transcript_path`` when it is a
regular ``rollout-*.jsonl`` file inside the Codex sessions root, otherwise an
exact session-id match on the rollout file name. There is deliberately no
"newest file" fallback: a missing or empty session id yields UNKNOWN instead of
another project's numbers, and several candidates are reported as ambiguous.

Compaction and rollback invalidate an older sample: when a
``context_compacted`` or ``thread_rolled_back`` event is newer than the last
token sample, the result is STALE and never produces a reminder.

The model's own statement about remaining context is not read: it is not a
measurement.
"""

from __future__ import annotations

import glob
import json
import os
import re

from .. import pressure

TAIL_BYTES = 8 * 1024 * 1024

_ROLLOUT_NAME = re.compile(r"^rollout-\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-(.+)\.jsonl$")
_STATE_CHANGING = frozenset({"context_compacted", "thread_rolled_back"})


def codex_home() -> str:
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def sessions_dir(home: str | None = None) -> str:
    return os.path.join(home or codex_home(), "sessions")


def rollout_session_id(path: str) -> str | None:
    """Session id encoded in a rollout file name, or None for other files."""
    match = _ROLLOUT_NAME.match(os.path.basename(path))
    return match.group(1) if match else None


def _within(path: str, root: str) -> bool:
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    return path == root or path.startswith(root + os.sep)


def resolve_rollout(
    session_id: str | None = None,
    transcript_path: str | None = None,
    home: str | None = None,
) -> tuple[str | None, str]:
    """Resolve one rollout file for one session. Returns (path, reason).

    An empty reason means resolved. Any doubt returns (None, reason): a
    monitoring hook must degrade to UNKNOWN rather than read a neighbouring
    session's numbers.
    """
    session = str(session_id).strip() if session_id else ""
    if not session:
        return None, "no session_id: refusing to guess a rollout file"
    base = os.path.realpath(sessions_dir(home))
    if isinstance(transcript_path, str) and transcript_path.strip():
        candidate = os.path.realpath(transcript_path.strip())
        if not _within(candidate, base):
            return None, "transcript_path is outside the Codex sessions root"
        owner = rollout_session_id(candidate)
        if owner is None:
            return None, "transcript_path is not a rollout-*.jsonl file"
        if owner != session:
            return None, "transcript_path does not belong to this session"
        if not os.path.isfile(candidate):
            return None, "transcript_path is not a regular file"
        return candidate, ""
    if not os.path.isdir(base):
        return None, "no Codex sessions directory"
    matches = []
    for path in glob.glob(os.path.join(base, "**", "rollout-*.jsonl"), recursive=True):
        if rollout_session_id(path) == session:
            matches.append(path)
    if not matches:
        return None, "no rollout file for this session"
    if len(matches) > 1:
        return None, "ambiguous: %d rollout files claim this session" % len(matches)
    return matches[0], ""


def _tail_lines(path: str, max_bytes: int = TAIL_BYTES) -> tuple[list[str], bool]:
    """Read the file tail. Returns (lines, truncated).

    Truncation can only drop *older* events, so it can cause a missing sample
    (which degrades to UNKNOWN) but never makes an older sample look newest.
    """
    size = os.path.getsize(path)
    truncated = size > max_bytes
    with open(path, "rb") as handle:
        if truncated:
            handle.seek(size - max_bytes)
            blob = handle.read()
            first_newline = blob.find(b"\n")
            blob = blob[first_newline + 1 :] if first_newline >= 0 else blob
        else:
            blob = handle.read()
    text = blob.decode("utf-8", errors="replace")
    return [line for line in text.split("\n") if line.strip()], truncated


def _state_change(etype, payload: dict) -> bool:
    """True for events that invalidate an earlier token sample.

    Codex writes these as ``event_msg`` with a ``payload.type`` of
    ``context_compacted`` / ``thread_rolled_back``; a top-level ``type`` is
    accepted too so an older/newer shape cannot silently bypass the guard.
    """
    if etype in _STATE_CHANGING:
        return True
    return etype == "event_msg" and payload.get("type") in _STATE_CHANGING


def _as_int(value) -> int | None:
    """A real integer token count, or None. Booleans and floats are rejected."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _iter_events(lines: list[str]):
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def latest_usage(path: str) -> dict | None:
    """Return the newest occupancy sample plus the native window and staleness.

    Only the last model call is used. A sample is rejected when the numbers are
    missing, non-integer, negative or zero, so a corrupt record can never turn
    into a percentage.
    """
    lines, truncated = _tail_lines(path)
    events = list(_iter_events(lines))
    usage = None
    window = None
    state_change_ts = None
    for index in range(len(events) - 1, -1, -1):
        event = events[index]
        etype = event.get("type")
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        timestamp = event.get("timestamp") if isinstance(event.get("timestamp"), str) else ""
        is_count = etype == "event_msg" and payload.get("type") == "token_count"
        if usage is None:
            sample = None
            event_name = ""
            if etype == "token_usage_record" and isinstance(payload.get("usage"), dict):
                sample = payload["usage"]
                event_name = "token_usage_record"
            elif is_count:
                sample = (payload.get("info") or {}).get("last_token_usage")
                event_name = "token_count"
            if isinstance(sample, dict):
                input_tokens = _as_int(sample.get("input_tokens"))
                output_tokens = _as_int(sample.get("output_tokens"))
                if (
                    input_tokens is not None
                    and output_tokens is not None
                    and input_tokens >= 0
                    and output_tokens >= 0
                    and input_tokens + output_tokens > 0
                ):
                    if is_count:
                        info = payload.get("info") or {}
                        turn_total = None
                        thread_total = _as_int((info.get("total_token_usage") or {}).get("total_tokens"))
                        native_window = _as_int(info.get("model_context_window"))
                        if window is None and native_window and native_window > 0:
                            window = native_window
                    else:
                        turn_total = _as_int((payload.get("turn_token_usage") or {}).get("total_tokens"))
                        thread_total = _as_int((payload.get("thread_token_usage") or {}).get("total_tokens"))
                    usage = {
                        "tokens": input_tokens + output_tokens,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "turn_total": turn_total,
                        "thread_total": thread_total,
                        "event": event_name,
                        "measured_at": timestamp or None,
                        "occupancy_kind": pressure.OCCUPANCY_LAST_CALL,
                    }
                    continue
            # Only state changes *newer* than the sample invalidate it; older ones
            # are already reflected in the sample we just took.
            if _state_change(etype, payload) and timestamp and state_change_ts is None:
                state_change_ts = timestamp
            continue
        if window is None and is_count:
            candidate = _as_int((payload.get("info") or {}).get("model_context_window"))
            if candidate is not None and candidate > 0:
                window = candidate
        if window is not None:
            break
    if usage is None:
        return None
    measured_at = usage.get("measured_at")
    stale_reason = None
    if state_change_ts and (not measured_at or measured_at < state_change_ts):
        stale_reason = "a compact/rollback event is newer than the last token sample"
    usage["window_native"] = window
    usage["stale_reason"] = stale_reason
    usage["tail_truncated"] = truncated
    return usage


def rollout_cwd(path: str) -> str | None:
    """The ``cwd`` recorded in the rollout's first ``session_meta`` record.

    Metadata only: the first line is read and only ``payload.cwd`` is returned.
    No message, tool output or conversation text is decoded or returned. Used by
    the UI to refuse showing one project's occupancy next to another project's
    handoff when a session id was typed by hand.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            first = handle.readline()
    except OSError:
        return None
    try:
        event = json.loads(first)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
    cwd = payload.get("cwd")
    return cwd.strip() if isinstance(cwd, str) and cwd.strip() else None


def latest_model(path: str) -> str | None:
    lines, _ = _tail_lines(path)
    for event in reversed(list(_iter_events(lines))):
        if event.get("type") == "turn_context":
            payload = event.get("payload") or {}
            model = payload.get("model")
            if isinstance(model, str) and model.strip():
                return model.strip()
    return None


def lookup_window_from_cache(model: str | None, home: str | None = None) -> int | None:
    if not model:
        return None
    cache_path = os.path.join(home or codex_home(), "models_cache.json")
    if not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    models = data.get("models")
    if isinstance(models, dict):
        models = list(models.values())
    if not isinstance(models, list):
        return None
    for entry in models:
        if not isinstance(entry, dict):
            continue
        names = {str(entry.get(key)) for key in ("slug", "id", "name", "model") if entry.get(key)}
        if model in names or model == entry.get("slug"):
            window = entry.get("context_window") or entry.get("max_context_window")
            if isinstance(window, int) and window > 0:
                return window
    return None


def measure(
    config,
    *,
    session_id: str | None = None,
    transcript_path: str | None = None,
    home: str | None = None,
    path: str | None = None,
) -> dict:
    """Full measurement result for evaluation, or an UNKNOWN snapshot.

    Priority: native ``model_context_window`` from the newest token_count, then
    an explicit AHH config window for that model, then Codex's model catalogue.
    Each result says where the number came from; a fallback window is never
    labelled native.
    """
    if path:
        if not os.path.isfile(path):
            return {"tokens": None, "window": None, "model": None, "source": pressure.SOURCE_UNKNOWN,
                    "usage_source": pressure.SOURCE_UNKNOWN, "window_source": "none",
                    "measured_at": None, "confidence": "unknown", "stale": False, "stale_reason": None,
                    "rollout": None, "reason": "explicit rollout path is not a regular file"}
        rollout = path
    else:
        rollout, reason = resolve_rollout(session_id, transcript_path, home)
        if not rollout:
            return {"tokens": None, "window": None, "model": None, "source": pressure.SOURCE_UNKNOWN,
                    "usage_source": pressure.SOURCE_UNKNOWN, "window_source": "none",
                    "measured_at": None, "confidence": "unknown", "stale": False, "stale_reason": None,
                    "rollout": None, "reason": reason}
    usage = latest_usage(rollout)
    model = latest_model(rollout)
    if not usage:
        return {"tokens": None, "window": None, "model": model, "source": pressure.SOURCE_UNKNOWN,
                "usage_source": pressure.SOURCE_UNKNOWN, "window_source": "none",
                "measured_at": None, "confidence": "unknown", "stale": False, "stale_reason": None,
                "rollout": rollout, "reason": "no token sample in the rollout tail"}
    stale_reason = usage.get("stale_reason")
    window = usage.get("window_native")
    window_source = "native" if window else "none"
    if not window:
        window = config.window_for(model)
        window_source = "config" if window else "none"
    if not window:
        window = lookup_window_from_cache(model, home)
        window_source = "cache" if window else "none"
    if not window:
        return {"tokens": usage["tokens"], "window": None, "model": model,
                "source": pressure.SOURCE_UNKNOWN, "usage_source": pressure.SOURCE_NATIVE,
                "window_source": "none", "measured_at": usage.get("measured_at"),
                "confidence": "stale" if stale_reason else "unknown",
                "stale": bool(stale_reason), "stale_reason": stale_reason,
                "tail_truncated": usage.get("tail_truncated"),
                "occupancy_kind": usage.get("occupancy_kind"),
                "rollout": rollout, "usage": usage,
                "reason": "no usable context window for model %r" % (model,)}
    if stale_reason:
        confidence = "stale"
    elif window_source != "native":
        confidence = "degraded"
    else:
        confidence = "native"
    return {
        "tokens": usage["tokens"],
        "window": window,
        "model": model,
        "source": pressure.SOURCE_UNKNOWN if stale_reason else pressure.SOURCE_NATIVE,
        "usage_source": pressure.SOURCE_NATIVE,
        "window_source": window_source,
        "measured_at": usage.get("measured_at"),
        "confidence": confidence,
        "stale": bool(stale_reason),
        "stale_reason": stale_reason,
        "tail_truncated": usage.get("tail_truncated"),
        "occupancy_kind": usage.get("occupancy_kind"),
        "rollout": rollout,
        "usage": usage,
    }


# --------------------------------------------------------------------------
# Hook handlers. Every failure path returns "" and exit code 0: a monitoring
# hook must never break the host session.
# --------------------------------------------------------------------------

_HOOK_EVENTS = {
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "PreCompact",
    "PostCompact",
    "Stop",
    "SubagentStart",
    "SubagentStop",
    "PreModelRequest",
    "PostModelRequest",
}

# Model-visible injection is only proven for these events in the current
# Codex release (learn.chatgpt.com/docs/hooks). Everything else is
# diagnostic/UI-only and must not pretend to steer the model.
_INJECTING_EVENTS = {"UserPromptSubmit"}


def _utc_now() -> str:
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _emit(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _effects(*, event: str, additional_context: str | None = None, system_message: str | None = None) -> str:
    out: dict = {}
    if additional_context:
        out["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": additional_context}
    if system_message:
        out["systemMessage"] = system_message
    return _emit(out) if out else ""


def _log(path: str | None, record: dict) -> None:
    """Append one JSON line to the hook log. Never writes to stdout.

    The parent directory is never created here. A hook may run in a project that
    has no AHH state at all (a global registration fires everywhere), and creating
    a directory is exactly the side effect that entry point must not have; if the
    log cannot be opened, the line is dropped rather than the layout created.
    """
    if not path:
        return
    record = dict(record)
    record.setdefault("ts", _utc_now())
    try:
        with open(path, "a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _record_post_model(store, session: str, payload: dict) -> dict:
    """Persist PostModelRequest.token_usage for diagnostics only.

    The official contract says this output is diagnostic: it cannot enter the
    model context. It is recorded so a later release can compare it with the
    rollout numbers instead of mixing two unverified sources today.
    """
    usage = payload.get("token_usage")
    record = {
        "ts": _utc_now(),
        "session_id": session,
        "status": payload.get("status"),
        "turn_id": payload.get("turn_id"),
        "token_usage": usage if isinstance(usage, dict) else None,
    }
    if isinstance(usage, dict):
        target = os.path.join(store.state_dir, "postmodel-%s.json" % (session[:16] or "default"))
        tmp = target + ".tmp"
        try:
            os.makedirs(store.state_dir, exist_ok=True)
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            os.replace(tmp, target)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return record


def note_from_pressure(result: dict, *, task_hint: str) -> str:
    if not result.get("notice"):
        return ""
    notice = result["notice"]
    if "save --task" in notice:
        return notice
    return notice + "\n" + task_hint


def resume_note(task: str, store) -> str:
    """Pointer text that reports what the file claims without endorsing it.

    The host adapter does not verify anything itself; it states the recorded
    protocol/status/revision/author so the model can tell a fresh PASS from a
    BLOCKED or UNVERIFIED handoff before it opens the file.

    Since R7-C1.5 it also states the integrity verdict, because a pointer that only
    echoes ``status=PASS`` cannot distinguish a published handoff from an edited one.
    The verdict comes from ``store.integrity_state`` — one small read, no file hashing —
    so the session-start budget stays intact.
    """
    meta: dict = {}
    try:
        loaded = store.read(task)
        meta = (loaded[0] if loaded else {}) or {}
    except (OSError, ValueError):
        meta = {}
    integrity: dict = {}
    try:
        integrity = store.integrity_state(task) or {}
    except (OSError, ValueError, AttributeError):
        integrity = {}
    state = integrity.get("state")

    facts = []
    if meta.get("protocol"):
        facts.append("协议 %s" % meta["protocol"])
    if meta.get("status"):
        label = "status=%s" % meta["status"]
        if state == "failed":
            # Never let a broken file's self-assessment read as a conclusion.
            label += "（完整性校验失败，此值不可信）"
        facts.append(label)
    if meta.get("revision") is not None:
        facts.append("revision %s" % meta["revision"])
    if meta.get("generated_by"):
        facts.append("来源 %s" % meta["generated_by"])
    head = ("[AHH] 交接 %s（%s）" % (task, "，".join(facts))) if facts else ("[AHH] 检测到已有交接文件")
    if state == "failed":
        guard = ("完整性校验失败：正文或元数据与发布的 body_hash 不符。不要按这里的 status 或断言继续任务；"
                 "先运行 verify 排查校验错误，必要时重新发布交接，再决定是否恢复。")
    else:
        if meta.get("status") and meta["status"] != "PASS":
            guard = ("该状态不是已验收结论：开始新工作前仍要读取它并独立复核 reverify 各项，"
                     "不要当成已完成。")
        else:
            guard = ("开始新工作前先读取它，并独立复核其中标记为 PASS 的内容"
                     "（文件哈希、证据路径），不要直接复用旧结论。")
        if state == "verified":
            guard += "完整性检查通过（body_hash 与正文、元数据一致）。"
        elif state == "unverified":
            guard += ("完整性未验证：历史文件没有 body_hash，正文未受摘要保护；"
                      "只能在有明确警告的前提下审慎恢复，不得宣称全文已校验。")
        else:
            guard += "完整性状态未知，按未验证处理。"
    return "%s。文件 .handoff/%s/CURRENT.md。%s如需继续，运行：python -m ahh resume --task %s" % (
        head, task, guard, task)


def handle_hook(
    event: str,
    payload: dict,
    store,
    config,
    *,
    task_hint: str = "python -m ahh save --task <task-id> --input -",
    log_path: str | None = None,
) -> str:
    """Return the JSON string to print on stdout (may be empty)."""
    try:
        return _handle(event, payload, store, config, task_hint=task_hint, log_path=log_path)
    except Exception as exc:  # noqa: BLE001 - a monitoring hook must never break the host
        _log(log_path, {"event": event, "error": type(exc).__name__})
        return ""


def _handle(event: str, payload: dict, store, config, *, task_hint: str, log_path: str | None) -> str:
    if event not in _HOOK_EVENTS:
        _log(log_path, {"event": event, "action": "ignored_unknown_event"})
        return ""
    session = str(payload.get("session_id") or payload.get("sessionId") or "default")
    latch = pressure.Latch(store.state_dir, session, config)

    if event == "SessionStart":
        source = str(payload.get("source") or "")
        if source == "compact":
            note = (
                "[AHH] 宿主刚刚压缩了会话历史（source=compact），早期细节可能已丢失。"
                "若任务尚未结束，请现在更新交接文件 CURRENT.md，把压缩前的决策、证据和待办写清；"
                "不要依赖已经丢失的细节。"
            )
            _log(log_path, {"event": event, "source": source, "action": "compact_notice"})
            return _effects(event=event, additional_context=note)
        tasks = store.list_tasks()
        if not tasks:
            _log(log_path, {"event": event, "source": source, "action": "silent_no_handoff"})
            return ""
        # Newest handoff, not alphabetically first: a second task in the same
        # project must not hide behind an older one.
        task = payload.get("ahh_task") or store.latest_task() or tasks[0]
        note = resume_note(task, store)
        meta = {}
        try:
            loaded = store.read(task)
            meta = (loaded[0] if loaded else {}) or {}
        except (OSError, ValueError):
            meta = {}
        _log(log_path, {"event": event, "source": source, "action": "resume_pointer", "task": task,
                        "tasks": tasks, "status": meta.get("status"), "revision": meta.get("revision")})
        return _effects(event=event, additional_context=note)

    if event == "PreCompact":
        try:
            latch.write({"armed": pressure.TIER_OK, "event": "PreCompact"})
        except OSError:
            pass
        _log(log_path, {"event": event, "action": "latch_reset"})
        return ""

    if event == "PostCompact":
        # systemMessage is a UI/event-stream warning; the model does not receive it.
        note = (
            "[AHH] 会话历史刚被压缩。若任务尚未结束，请在下一步更新 CURRENT.md。"
            "（此提示仅显示在界面，模型不可见；模型可见的提示走 SessionStart source=compact）"
        )
        _log(log_path, {"event": event, "action": "ui_only_notice"})
        return _effects(event=event, system_message=note)

    if event == "Stop":
        # Never block and never force a continuation: an autonomous Stop loop is
        # an infinite-continuation risk. Empty stdout on exit 0 is success.
        _log(log_path, {"event": event, "action": "no_block"})
        return ""

    if event in ("PostModelRequest", "PreModelRequest"):
        record = _record_post_model(store, session, payload)
        _log(log_path, {"event": event, "action": "diagnostic_recorded",
                        "status": record.get("status"),
                        "has_token_usage": bool(record.get("token_usage"))})
        return ""

    if event in _INJECTING_EVENTS:
        measured = measure(
            config,
            session_id=payload.get("session_id"),
            transcript_path=payload.get("transcript_path"),
        )
        result = pressure.evaluate(
            measured["tokens"],
            measured["window"],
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
        first = latch.consider(result)
        _log(log_path, {
            "event": event,
            "action": "evaluated",
            "tier": result.get("tier_name"),
            "percent": result.get("percent"),
            "source": result.get("source"),
            "window_source": measured.get("window_source"),
            "confidence": measured.get("confidence"),
            "measured_at": measured.get("measured_at"),
            "stale": result.get("stale"),
            "tokens": measured.get("tokens"),
            "window": measured.get("window"),
            "notified": bool(first),
        })
        if not first:
            return ""
        note = note_from_pressure(result, task_hint=task_hint)
        return _effects(event=event, additional_context=note) if note else ""

    _log(log_path, {"event": event, "action": "silent"})
    return ""
