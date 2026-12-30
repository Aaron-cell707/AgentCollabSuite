"""R8-P1: the context-capacity status shown for *one selected session*.

Every test here is about a claim the window must not make: a number that belongs
to another session, a project-wide observation passed off as this session's value,
a percentage derived from message counts, or a still-live tier computed from a
sample that a compaction already invalidated.

The rollouts below are synthetic: only ``session_meta`` (id + cwd), a
``turn_context`` model name and ``token_count`` numbers/timestamps are written.
No prompt, message or tool output exists in them, so nothing here can accidentally
test conversation reading.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest

from ahh import context, pressure
from ahh.config import DEFAULT_CONFIG, Config

SESSION_A = "aaaa1111-2222-3333-4444-555566667777"
SESSION_B = "bbbb1111-2222-3333-4444-555566667777"
WINDOW = 475000


def make_config(**overrides) -> Config:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = dict(data[key], **value)
        else:
            data[key] = value
    config = Config(data)
    config.validate()
    return config


def iso(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - seconds_ago)) + ".000Z"


def session_meta(session_id: str, cwd: str) -> dict:
    return {"type": "session_meta", "timestamp": iso(3600),
            "payload": {"id": session_id, "cwd": cwd}}


def turn_context(model: str) -> dict:
    return {"type": "turn_context", "timestamp": iso(1800), "payload": {"model": model}}


def token_count(tokens: int, *, window: int | None = WINDOW, seconds_ago: float = 60,
                thread_total: int | None = None, turn_total: int | None = None) -> dict:
    info = {
        "last_token_usage": {"input_tokens": tokens - 384, "output_tokens": 384, "total_tokens": tokens},
        "total_token_usage": {"total_tokens": thread_total if thread_total is not None else tokens * 3},
    }
    if window is not None:
        info["model_context_window"] = window
    payload = {"type": "token_count", "info": info}
    if turn_total is not None:
        info["total_token_usage"]["total_tokens"] = turn_total
    return {"type": "event_msg", "timestamp": iso(seconds_ago), "payload": payload}


def state_event(kind: str, seconds_ago: float = 10) -> dict:
    return {"type": "event_msg", "timestamp": iso(seconds_ago), "payload": {"type": kind}}


class Lab(unittest.TestCase):
    """A throwaway CODEX_HOME plus a project root, both under one temp dir."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ahh ctx 测试 ")
        self.root = os.path.join(self.tmp.name, "项目 带 空格")
        os.makedirs(self.root)
        self.home = os.path.join(self.tmp.name, "codex-home")
        self.sessions = os.path.join(self.home, "sessions")
        os.makedirs(self.sessions)
        self.config = make_config()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, events, session_id=SESSION_A, day=None):
        day = day or time.strftime("%Y/%m/%d")
        directory = os.path.join(self.sessions, *day.split("/"))
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, "rollout-2026-11-19T00-00-00-%s.jsonl" % session_id)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return path

    def resolve(self, session_id=SESSION_A, *, agent="codex", project=None, now=None, **kwargs):
        return context.resolve(
            self.config, agent=agent, session_id=session_id,
            project_root=self.root if project is None else project,
            home=self.home, now=now, **kwargs)


class NativeDataTests(Lab):
    def test_native_sample_reports_one_session_numbers(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(23784)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertTrue(result["available"], result["detail"])
        self.assertEqual(result["tokens"], 23784)
        self.assertEqual(result["window"], WINDOW)
        self.assertEqual(result["percent"], 5.0)
        self.assertEqual(result["tier"], pressure.TIER_OK)
        self.assertEqual(result["freshness"], "fresh")
        self.assertFalse(result["alert_eligible"])
        self.assertIn("23,784 / 475,000 tokens", result["line"])
        self.assertIn("5.0%", result["line"])
        self.assertIn(SESSION_A[:8], result["detail"])
        self.assertIn("窗口来源 原生", result["detail"])

    def test_no_sample_is_unknown_not_zero(self):
        self.write([session_meta(SESSION_A, self.root)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertFalse(result["available"])
        self.assertIsNone(result["percent"])
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertIn("上下文占用：未知", result["line"])
        self.assertIn("token 样本", result["line"])

    def test_missing_session_id_is_unknown_with_the_required_sentence(self):
        result = self.resolve("")
        self.assertFalse(result["available"])
        self.assertIn("上下文占用：未知", result["line"])

    def test_huge_tokens_without_window_is_unknown_not_guessed(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-unknown-model"),
                    token_count(22000, window=None)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertFalse(result["available"])
        self.assertIn("缺少上下文窗口容量", result["line"])

    def test_non_codex_agent_has_no_session_level_data(self):
        result = self.resolve(SESSION_A, agent="doubao")
        self.assertFalse(result["available"])
        self.assertIn("没有会话级数据", result["line"])
        self.assertIn("不会用消息条数", result["detail"])


class FreshnessTests(Lab):
    def test_expired_sample_shows_its_number_but_claims_no_tier(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(380000, seconds_ago=8 * 3600)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertTrue(result["available"])
        self.assertEqual(result["freshness"], "expired")
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertFalse(result["alert_eligible"])
        self.assertEqual(result["percent"], 80.0)  # shown, but labelled historical
        self.assertIn("已过期", result["line"])
        self.assertIn("历史样本", result["line"])
        self.assertIn("阈值", result["reason"])

    def test_lagging_sample_still_alerts_and_is_labelled(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(int(WINDOW * 0.8), seconds_ago=1800)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertEqual(result["freshness"], "lagging")
        self.assertEqual(result["tier"], pressure.TIER_HANDOFF)
        self.assertTrue(result["alert_eligible"])
        self.assertIn("可能已落后", result["line"])

    def test_compaction_after_the_sample_invalidates_it(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(400000, seconds_ago=600),
                    state_event("context_compacted", 30)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertEqual(result["freshness"], "stale")
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertFalse(result["alert_eligible"])
        self.assertIn("压缩", result["line"])
        self.assertIn("阈值评估已暂停", result["reason"])

    def test_invalid_timestamp_is_unknown_age_not_now(self):
        events = [session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                  token_count(200000)]
        events[-1]["timestamp"] = "not-a-timestamp"
        self.write(events, SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertEqual(result["freshness"], "unknown_age")
        self.assertFalse(result["alert_eligible"])


class IsolationTests(Lab):
    def test_each_session_reports_its_own_numbers(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(23784)], SESSION_A)
        self.write([session_meta(SESSION_B, self.root), turn_context("gpt-6.1-sol"),
                    token_count(420000)], SESSION_B)
        a = self.resolve(SESSION_A)
        b = self.resolve(SESSION_B)
        self.assertEqual(a["tokens"], 23784)
        self.assertEqual(b["tokens"], 420000)
        self.assertEqual(a["tier"], pressure.TIER_OK)
        self.assertEqual(b["tier"], pressure.TIER_PROTECT)

    def test_another_projects_session_is_refused(self):
        other = os.path.join(self.tmp.name, "另一个项目")
        os.makedirs(other)
        self.write([session_meta(SESSION_A, other), turn_context("gpt-6.1-sol"),
                    token_count(23784)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertFalse(result["available"])
        self.assertIn("不属于本项目", result["line"])
        self.assertIn(other, result["detail"])

    def test_unknown_session_id_never_falls_back_to_the_newest_rollout(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(23784)], SESSION_A)
        result = self.resolve("99999999-0000-0000-0000-000000000000")
        self.assertFalse(result["available"])
        self.assertIn("未知", result["line"])

    def test_cumulative_total_used_as_occupancy_is_refused(self):
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(300000, thread_total=30000)], SESSION_A)
        result = self.resolve(SESSION_A)
        self.assertFalse(result["available"])
        self.assertIn("累计", result["detail"])


class ThresholdBoundaryTests(Lab):
    def _at(self, ratio: float) -> dict:
        tokens = int(WINDOW * ratio)
        self.write([session_meta(SESSION_A, self.root), turn_context("gpt-6.1-sol"),
                    token_count(tokens)], SESSION_A)
        return self.resolve(SESSION_A)

    def test_just_below_65_is_ok(self):
        self.assertEqual(self._at(0.6499)["tier"], pressure.TIER_OK)

    def test_exactly_65_is_warn(self):
        result = self._at(0.65)
        self.assertEqual(result["tier"], pressure.TIER_WARN)
        self.assertTrue(result["alert_eligible"])

    def test_exactly_75_is_handoff(self):
        self.assertEqual(self._at(0.75)["tier"], pressure.TIER_HANDOFF)

    def test_exactly_85_is_protect(self):
        self.assertEqual(self._at(0.85)["tier"], pressure.TIER_PROTECT)

    def test_just_below_85_stays_handoff(self):
        self.assertEqual(self._at(0.849)["tier"], pressure.TIER_HANDOFF)

    def test_threshold_text_uses_the_configured_numbers(self):
        result = self._at(0.65)
        self.assertIn("≥65%", result["line"])


class AlertLatchTests(unittest.TestCase):
    def _result(self, tier, ratio):
        return {"available": True, "alert_eligible": tier >= pressure.TIER_WARN,
                "tier": tier, "ratio": ratio}

    def test_same_tier_is_announced_once(self):
        latch = context.AlertLatch(reset_below=0.55)
        key = context.AlertLatch.key_for("codex", SESSION_A)
        self.assertTrue(latch.consider(key, self._result(pressure.TIER_WARN, 0.66)))
        self.assertFalse(latch.consider(key, self._result(pressure.TIER_WARN, 0.70)))
        self.assertTrue(latch.consider(key, self._result(pressure.TIER_HANDOFF, 0.76)))
        self.assertFalse(latch.consider(key, self._result(pressure.TIER_HANDOFF, 0.80)))
        self.assertTrue(latch.consider(key, self._result(pressure.TIER_PROTECT, 0.86)))

    def test_sessions_do_not_share_state(self):
        latch = context.AlertLatch(reset_below=0.55)
        a = context.AlertLatch.key_for("codex", SESSION_A)
        b = context.AlertLatch.key_for("codex", SESSION_B)
        self.assertTrue(latch.consider(a, self._result(pressure.TIER_HANDOFF, 0.76)))
        self.assertTrue(latch.consider(b, self._result(pressure.TIER_HANDOFF, 0.76)),
                        "switching session must not inherit the previous session's tier")

    def test_compaction_drop_rearms_the_same_session(self):
        latch = context.AlertLatch(reset_below=0.55)
        key = context.AlertLatch.key_for("codex", SESSION_A)
        self.assertTrue(latch.consider(key, self._result(pressure.TIER_HANDOFF, 0.76)))
        self.assertFalse(latch.consider(key, self._result(pressure.TIER_OK, 0.30)))
        self.assertTrue(latch.consider(key, self._result(pressure.TIER_WARN, 0.66)),
                        "after the context dropped, reaching 65% again is news")

    def test_no_data_never_alerts(self):
        latch = context.AlertLatch()
        unavailable = {"available": False, "alert_eligible": False,
                       "tier": pressure.TIER_UNKNOWN, "ratio": None}
        self.assertFalse(latch.consider("k", unavailable))

    def test_reset_clears_everything(self):
        latch = context.AlertLatch(reset_below=0.55)
        key = context.AlertLatch.key_for("codex", SESSION_A)
        latch.consider(key, self._result(pressure.TIER_PROTECT, 0.90))
        latch.reset()
        self.assertEqual(latch.armed(key), pressure.TIER_OK)


if __name__ == "__main__":
    unittest.main()
