"""Codex adapter tests: real rollout shape, cumulative-value refusal, hook behaviour."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

from ahh import pressure
from ahh.config import Config, DEFAULT_CONFIG
from ahh.adapters import codex
from ahh.store import Store

WINDOW = 500000


def make_config(window=WINDOW) -> Config:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    data["windows"]["default"] = window
    config = Config(data)
    config.validate()
    return config


def usage_record(input_tokens, output_tokens, turn_total=11955987, thread_total=11955987):
    return {
        "timestamp": "2026-11-14T01:00:00.000Z",
        "type": "token_usage_record",
        "payload": {
            "session_id": "s-1",
            "turn_id": "t-1",
            "usage": {
                "input_tokens": input_tokens,
                "cached_input_tokens": input_tokens // 2,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": 0,
                "total_tokens": input_tokens + output_tokens,
            },
            "turn_token_usage": {"input_tokens": turn_total, "total_tokens": turn_total},
            "thread_token_usage": {"input_tokens": thread_total, "total_tokens": thread_total},
        },
    }


def write_rollout(directory: str, records, model="gpt-6.1-sol", name="rollout-2026-11-14T10-00-00-s-1.jsonl") -> str:
    path = os.path.join(directory, "2026", "11", "14", name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    lines = [
        {"type": "session_meta", "payload": {"id": "s-1", "model_provider": "openai"}},
        {"type": "turn_context", "payload": {"model": model}},
    ]
    for record in records:
        lines.append(record)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        for entry in lines:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return path


class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.sessions = os.path.join(self.home, "sessions")
        os.makedirs(self.sessions)
        self.config = make_config()

    def tearDown(self):
        self.tmp.cleanup()

    def test_uses_last_usage_and_ignores_cumulative_totals(self):
        write_rollout(self.sessions, [usage_record(120000, 500), usage_record(400000, 900)])
        measured = codex.measure(self.config, session_id="s-1", home=self.home)
        self.assertEqual(measured["tokens"], 400900)
        self.assertEqual(measured["source"], pressure.SOURCE_NATIVE)
        self.assertEqual(measured["model"], "gpt-6.1-sol")
        self.assertEqual(measured["window"], WINDOW)
        self.assertNotEqual(measured["tokens"], 11955987)

    def test_older_token_count_shape_still_parses(self):
        legacy = {
            "type": "event_msg",
            "payload": {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 388000,
                                                                              "input_tokens": 387000,
                                                                              "output_tokens": 1000}}},
        }
        write_rollout(self.sessions, [legacy])
        measured = codex.measure(self.config, session_id="s-1", home=self.home)
        self.assertEqual(measured["tokens"], 388000)

    def test_missing_window_degrades_to_unknown(self):
        write_rollout(self.sessions, [usage_record(400000, 900)])
        measured = codex.measure(make_config(window=0), session_id="s-1", home=self.home)
        self.assertEqual(measured["source"], pressure.SOURCE_UNKNOWN)
        self.assertIsNone(measured["window"])

    def test_no_rollout_degrades_to_unknown(self):
        measured = codex.measure(self.config, home=self.home)
        self.assertEqual(measured["source"], pressure.SOURCE_UNKNOWN)
        self.assertIsNone(measured["tokens"])

    def test_window_from_models_cache(self):
        write_rollout(self.sessions, [usage_record(400000, 900)])
        cache = {"models": [{"slug": "gpt-6.1-sol", "context_window": 872000}]}
        with open(os.path.join(self.home, "models_cache.json"), "w", encoding="utf-8") as handle:
            json.dump(cache, handle)
        measured = codex.measure(make_config(window=0), session_id="s-1", home=self.home)
        self.assertEqual(measured["window"], 872000)


class HookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.home = os.path.join(self.root, "codex-home")
        self.sessions = os.path.join(self.home, "sessions")
        os.makedirs(self.sessions)
        self.config = make_config()
        self.store = Store(self.root, self.config)
        self.store.ensure_layout()
        self.patch = mock.patch.dict(os.environ, {"CODEX_HOME": self.home})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def emit(self, event, payload=None, log=None):
        return codex.handle_hook(
            event, payload or {"session_id": "s-1", "cwd": self.root}, self.store, self.config, log_path=log
        )

    def test_prompt_submit_emits_one_reminder_per_tier(self):
        write_rollout(self.sessions, [usage_record(400000, 900)])
        first = self.emit("UserPromptSubmit")
        self.assertTrue(first)
        parsed = json.loads(first)
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        self.assertIn("additionalContext", parsed["hookSpecificOutput"])
        self.assertIn("HANDOFF", parsed["hookSpecificOutput"]["additionalContext"])
        second = self.emit("UserPromptSubmit")
        self.assertEqual(second, "")

    def test_stop_hook_is_silent_and_never_continues(self):
        write_rollout(self.sessions, [usage_record(480000, 900)])
        # Exit 0 with no output is "success, keep going". Any reason/decision
        # field would risk an autonomous continuation loop.
        self.assertEqual(self.emit("Stop"), "")

    def test_post_model_request_records_usage_without_injecting(self):
        payload = {
            "session_id": "s-1",
            "cwd": self.root,
            "status": "completed",
            "turn_id": "t-1",
            "token_usage": {"input_tokens": 400000, "output_tokens": 900, "total_tokens": 400900},
        }
        self.assertEqual(self.emit("PostModelRequest", payload), "")
        record = os.path.join(self.store.state_dir, "postmodel-s-1.json")
        self.assertTrue(os.path.isfile(record))
        data = json.loads(open(record, "r", encoding="utf-8").read())
        self.assertEqual(data["token_usage"]["total_tokens"], 400900)

    def test_session_start_after_compact_asks_for_a_new_handoff(self):
        out = self.emit("SessionStart", {"session_id": "s-1", "cwd": self.root, "source": "compact"})
        parsed = json.loads(out)
        self.assertIn("压缩", parsed["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(parsed["hookSpecificOutput"]["hookEventName"], "SessionStart")

    def test_post_compact_is_ui_only(self):
        out = self.emit("PostCompact")
        parsed = json.loads(out)
        self.assertIn("systemMessage", parsed)
        self.assertNotIn("hookSpecificOutput", parsed)

    def test_post_tool_use_does_not_inject_model_context(self):
        write_rollout(self.sessions, [usage_record(480000, 900)])
        self.assertEqual(self.emit("PostToolUse"), "")

    def test_hook_log_records_decisions_on_disk_only(self):
        log = os.path.join(self.root, ".handoff", ".state", "hook.log")
        write_rollout(self.sessions, [usage_record(400000, 900)])
        out = self.emit("UserPromptSubmit", log=log)
        self.assertTrue(out.startswith("{"))
        lines = [json.loads(line) for line in open(log, "r", encoding="utf-8").read().splitlines() if line.strip()]
        self.assertEqual(lines[-1]["event"], "UserPromptSubmit")
        self.assertTrue(lines[-1]["notified"])

    def test_pre_compact_resets_latch_without_output(self):
        write_rollout(self.sessions, [usage_record(400000, 900)])
        self.emit("UserPromptSubmit")
        self.assertEqual(self.emit("PreCompact"), "")
        self.assertTrue(self.emit("UserPromptSubmit"))

    def test_session_start_points_at_handoff(self):
        from tests.test_store import draft

        self.store.publish(draft(task_id="task-x"))
        out = self.emit("SessionStart", {"session_id": "s-2", "cwd": self.root})
        self.assertIn(".handoff/task-x/CURRENT.md", out)
        self.assertIn("独立复核", out)

    def test_session_start_prefers_the_newest_handoff(self):
        from tests.test_store import draft

        # Alphabetically "doubao-r4a" comes first; the newer file must win.
        self.store.publish(draft(task_id="doubao-r4a", status="PASS"))
        self.store.publish(draft(task_id="doubao-r4b", status="PASS"), generated_by="doubao")
        out = self.emit("SessionStart", {"session_id": "s-4", "cwd": self.root})
        self.assertIn(".handoff/doubao-r4b/CURRENT.md", out)
        self.assertNotIn(".handoff/doubao-r4a/CURRENT.md", out)
        self.assertIn("来源 doubao", out)
        self.assertIn("status=PASS", out)
        self.assertIn("协议 ahh/1", out)

    def test_resume_note_does_not_call_a_blocked_handoff_verified(self):
        from tests.test_store import draft

        self.store.publish(draft(task_id="t-blocked", status="BLOCKED"))
        note = codex.resume_note("t-blocked", self.store)
        self.assertIn("status=BLOCKED", note)
        self.assertIn("不是已验收结论", note)
        self.assertNotIn("标记为 PASS 的内容", note)

    def test_session_start_is_silent_without_handoff(self):
        self.assertEqual(self.emit("SessionStart", {"session_id": "s-3", "cwd": self.root}), "")

    def test_missing_codex_home_does_not_raise(self):
        empty_home = os.path.join(self.root, "empty-home")
        os.makedirs(empty_home)
        with mock.patch.dict(os.environ, {"CODEX_HOME": empty_home}):
            self.assertEqual(self.emit("UserPromptSubmit"), "")

    def test_unknown_event_is_ignored(self):
        self.assertEqual(self.emit("NotARealEvent"), "")

    def test_malformed_payload_is_ignored(self):
        self.assertEqual(codex.handle_hook("UserPromptSubmit", {"cwd": self.root}, self.store, self.config), "")


if __name__ == "__main__":
    unittest.main()
