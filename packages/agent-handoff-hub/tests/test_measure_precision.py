"""P3-B: Codex measurement precision, session isolation and safe degradation.

The fixture ``fixtures/codex_p2_tokens.jsonl`` copies only the real P2 pilot
session's token-count events (timestamps and numbers) plus a synthetic
session_meta. No prompt, message, tool output or other user text is included.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from ahh import pressure
from ahh.adapters import codex
from ahh.config import DEFAULT_CONFIG, Config
from ahh.store import Store

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "codex_p2_tokens.jsonl")
SESSION = "p2fixture"
OTHER_SESSION = "other-session"
ROLLOUT_NAME = "rollout-2026-11-15T08-31-51-p2fixture.jsonl"
DAY = ("2026", "11", "15")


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


def count_event(input_tokens, output_tokens, *, window=475000, thread_total=None,
                ts="2026-11-15T00:36:54.180Z"):
    return {
        "type": "event_msg",
        "timestamp": ts,
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": {
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                },
                "total_token_usage": {"total_tokens": thread_total or input_tokens + output_tokens},
                "model_context_window": window,
            },
        },
    }


def record_event(input_tokens, output_tokens, *, thread_total=328331, ts="2026-11-15T00:36:54.178Z"):
    return {
        "type": "token_usage_record",
        "timestamp": ts,
        "payload": {
            "session_id": SESSION,
            "usage": {
                # cached/reasoning are already inside input/output: never re-added
                "input_tokens": input_tokens,
                "cached_input_tokens": input_tokens // 2,
                "output_tokens": output_tokens,
                "reasoning_output_tokens": 0,
                "total_tokens": input_tokens + output_tokens,
            },
            "turn_token_usage": {"total_tokens": thread_total},
            "thread_token_usage": {"total_tokens": thread_total},
        },
    }


def state_event(kind, ts):
    return {"type": "event_msg", "timestamp": ts, "payload": {"type": kind}}


def session_start(model="gpt-6.1-sol"):
    return [
        {"type": "session_meta", "timestamp": "2026-11-15T00:31:51.000Z",
         "payload": {"id": SESSION}},
        {"type": "turn_context", "timestamp": "2026-11-15T00:34:31.427Z",
         "payload": {"model": model}},
    ]


class Sandbox(unittest.TestCase):
    """A throwaway CODEX_HOME shaped like the real one."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.home = os.path.join(self.root, "codex-home")
        self.sessions = os.path.join(self.home, "sessions")
        os.makedirs(self.sessions)
        self.config = make_config()

    def tearDown(self):
        self.tmp.cleanup()

    def _path(self, name=ROLLOUT_NAME, day=DAY):
        directory = os.path.join(self.sessions, *day)
        os.makedirs(directory, exist_ok=True)
        return os.path.join(directory, name)

    def write_events(self, events, name=ROLLOUT_NAME, day=DAY):
        path = self._path(name, day)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            for event in events:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")
        return path

    def plant_fixture(self, name=ROLLOUT_NAME, day=DAY):
        path = self._path(name, day)
        shutil.copyfile(FIXTURE, path)
        return path


class NativeSampleTests(Sandbox):
    def test_first_turn_without_a_sample_is_unknown(self):
        self.write_events(session_start())
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertEqual(measured["source"], pressure.SOURCE_UNKNOWN)
        self.assertIn("no token sample", measured["reason"])

    def test_real_p2_sample_is_read_natively(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["tokens"], 46183)  # 44783 input + 1400 output
        self.assertEqual(measured["window"], 475000)  # native, not the 500000 cache value
        self.assertEqual(measured["window_source"], "native")
        self.assertEqual(measured["usage_source"], pressure.SOURCE_NATIVE)
        self.assertEqual(measured["source"], pressure.SOURCE_NATIVE)
        self.assertEqual(measured["confidence"], "native")
        self.assertEqual(measured["model"], "gpt-6.1-sol")
        self.assertEqual(measured["measured_at"], "2026-11-15T00:36:54.180Z")
        self.assertFalse(measured["stale"])

    def test_percent_of_the_real_sample_is_9_7(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        result = pressure.evaluate(measured["tokens"], measured["window"], self.config,
                                   model=measured["model"], source=measured["source"],
                                   measured_at=measured["measured_at"],
                                   window_source=measured["window_source"])
        self.assertEqual(result["percent"], 9.7)
        self.assertEqual(result["tier"], pressure.TIER_OK)

    def test_native_window_beats_cache_and_config(self):
        self.plant_fixture()
        cache = {"models": [{"slug": "gpt-6.1-sol", "context_window": 500000}]}
        with open(os.path.join(self.home, "models_cache.json"), "w", encoding="utf-8") as handle:
            json.dump(cache, handle)
        config = make_config(windows={"default": 500000, "by_model": {}})
        measured = codex.measure(config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["window"], 475000)
        self.assertEqual(measured["window_source"], "native")

    def test_thread_total_is_never_used_as_occupancy(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["usage"]["thread_total"], 328331)
        self.assertEqual(measured["tokens"], 46183)
        self.assertNotEqual(measured["tokens"], measured["usage"]["thread_total"])
        result = pressure.evaluate(measured["tokens"], measured["window"], self.config,
                                   turn_total=measured["usage"]["thread_total"],
                                   thread_total=measured["usage"]["thread_total"])
        self.assertEqual(result["tier"], pressure.TIER_OK)

    def test_cached_and_reasoning_tokens_are_not_added_twice(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        usage = measured["usage"]
        self.assertEqual(usage["tokens"], usage["input_tokens"] + usage["output_tokens"])


class SessionIsolationTests(Sandbox):
    def test_empty_session_is_unknown_and_reads_nothing(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id="", home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIsNone(measured["rollout"])
        self.assertIn("no session_id", measured["reason"])

    def test_missing_session_id_is_unknown(self):
        self.plant_fixture()
        measured = codex.measure(self.config, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIsNone(measured["rollout"])

    def test_unknown_session_does_not_fall_back_to_the_newest_file(self):
        self.plant_fixture(name="rollout-2026-11-15T08-31-51-other-session.jsonl")
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIn("no rollout file", measured["reason"])

    def test_prefix_is_not_a_session_match(self):
        self.plant_fixture()
        measured = codex.measure(self.config, session_id="p2fixt", home=self.home)
        self.assertIsNone(measured["tokens"])

    def test_two_files_claiming_the_session_are_ambiguous(self):
        self.plant_fixture()
        self.plant_fixture(day=("2026", "11", "14"))
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIn("ambiguous", measured["reason"])

    def test_transcript_path_resolves_the_ambiguity(self):
        first = self.plant_fixture()
        self.plant_fixture(day=("2026", "11", "14"))
        measured = codex.measure(self.config, session_id=SESSION, transcript_path=first, home=self.home)
        self.assertEqual(measured["tokens"], 46183)
        self.assertEqual(measured["rollout"], first)

    def test_transcript_of_another_session_is_rejected(self):
        self.plant_fixture()
        other = self.write_events(
            session_start() + [count_event(400000, 500)],
            name="rollout-2026-11-15T08-31-51-other-session.jsonl",
        )
        measured = codex.measure(self.config, session_id=SESSION, transcript_path=other, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIn("does not belong", measured["reason"])

    def test_transcript_outside_the_sessions_root_is_rejected(self):
        outside = os.path.join(self.root, "elsewhere")
        os.makedirs(outside)
        path = os.path.join(outside, ROLLOUT_NAME)
        shutil.copyfile(FIXTURE, path)
        measured = codex.measure(self.config, session_id=SESSION, transcript_path=path, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIn("outside", measured["reason"])

    def test_transcript_traversal_is_rejected(self):
        self.plant_fixture()
        outside = os.path.join(self.root, "elsewhere")
        os.makedirs(outside)
        path = os.path.join(outside, ROLLOUT_NAME)
        shutil.copyfile(FIXTURE, path)
        sneaky = os.path.join(self.sessions, "..", "..", "elsewhere", ROLLOUT_NAME)
        measured = codex.measure(self.config, session_id=SESSION, transcript_path=sneaky, home=self.home)
        self.assertIsNone(measured["tokens"])

    def test_transcript_that_is_not_a_rollout_file_is_rejected(self):
        path = self._path("transcript.jsonl")
        shutil.copyfile(FIXTURE, path)
        measured = codex.measure(self.config, session_id=SESSION, transcript_path=path, home=self.home)
        self.assertIsNone(measured["tokens"])
        self.assertIn("not a rollout", measured["reason"])


class StalenessTests(Sandbox):
    def test_compact_newer_than_the_sample_is_stale(self):
        self.write_events(session_start() + [record_event(400000, 900)]
                          + [state_event("context_compacted", "2026-11-15T00:40:00.000Z")])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertTrue(measured["stale"])
        self.assertEqual(measured["source"], pressure.SOURCE_UNKNOWN)
        self.assertEqual(measured["confidence"], "stale")

    def test_rollback_newer_than_the_sample_is_stale(self):
        self.write_events(session_start() + [record_event(400000, 900)]
                          + [state_event("thread_rolled_back", "2026-11-15T00:41:00.000Z")])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertTrue(measured["stale"])

    def test_compact_older_than_the_sample_keeps_it_native(self):
        self.write_events(session_start()
                          + [state_event("context_compacted", "2026-11-15T00:20:00.000Z")]
                          + [record_event(400000, 900), count_event(400000, 900)])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertFalse(measured["stale"])
        self.assertEqual(measured["source"], pressure.SOURCE_NATIVE)

    def test_stale_measurement_never_notifies(self):
        self.write_events(session_start() + [record_event(460000, 900)]
                          + [state_event("context_compacted", "2026-11-15T00:40:00.000Z")])
        result = pressure.evaluate(461000, 475000, self.config, stale_reason="compact newer than sample")
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertTrue(result["stale"])
        self.assertIn("[AHH][STALE]", result["notice"])


class DegradationTests(Sandbox):
    def test_native_window_missing_uses_config_and_labels_it(self):
        self.write_events(session_start() + [record_event(400000, 900)])
        config = make_config(windows={"default": 500000, "by_model": {}})
        measured = codex.measure(config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["window"], 500000)
        self.assertEqual(measured["window_source"], "config")
        self.assertEqual(measured["confidence"], "degraded")

    def test_native_window_missing_uses_the_cache_and_labels_it(self):
        self.write_events(session_start() + [record_event(400000, 900)])
        cache = {"models": [{"slug": "gpt-6.1-sol", "context_window": 872000}]}
        with open(os.path.join(self.home, "models_cache.json"), "w", encoding="utf-8") as handle:
            json.dump(cache, handle)
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["window"], 872000)
        self.assertEqual(measured["window_source"], "cache")

    def test_no_window_anywhere_is_unknown(self):
        self.write_events(session_start() + [record_event(400000, 900)])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["window"])
        self.assertEqual(measured["source"], pressure.SOURCE_UNKNOWN)

    def test_negative_tokens_are_not_a_measurement(self):
        self.write_events(session_start() + [record_event(-5, 900)])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])

    def test_zero_tokens_are_not_a_measurement(self):
        self.write_events(session_start() + [record_event(0, 0)])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])

    def test_string_tokens_are_rejected(self):
        event = record_event(400000, 900)
        event["payload"]["usage"]["input_tokens"] = "400000"
        self.write_events(session_start() + [event])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertIsNone(measured["tokens"])

    def test_malformed_line_does_not_break_the_sample(self):
        self.write_events(session_start() + [record_event(44783, 1400), count_event(44783, 1400)])
        with open(self._path(), "a", encoding="utf-8", newline="\n") as handle:
            handle.write("{not json at all\n")
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        self.assertEqual(measured["tokens"], 46183)

    def test_tokens_above_the_window_are_an_anomaly_not_protect(self):
        result = pressure.evaluate(480000, 475000, self.config)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertTrue(result["anomaly"])
        self.assertNotIn("[AHH][PROTECT]", result["notice"])

    def test_negative_tokens_never_produce_a_percentage(self):
        result = pressure.evaluate(-1, 475000, self.config)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertTrue(result["anomaly"])
        self.assertIsNone(result["percent"])

    def test_zero_window_is_unknown(self):
        result = pressure.evaluate(400000, 0, self.config)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)


class HookBehaviourTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.project = os.path.join(self.root, "project")
        os.makedirs(self.project)
        self.store = Store(self.project, self.config)
        self.store.ensure_layout()
        self.patch = mock.patch.dict(os.environ, {"CODEX_HOME": self.home})
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        super().tearDown()

    def emit(self, event, payload=None, log=None):
        return codex.handle_hook(
            event,
            payload or {"session_id": SESSION, "cwd": self.project},
            self.store,
            self.config,
            log_path=log,
        )

    def test_second_prompt_uses_native_measurement_and_dedupes(self):
        self.write_events(
            session_start()
            + [record_event(200000, 500, thread_total=200500), count_event(200000, 500, thread_total=200500)]
            + [record_event(400000, 900, thread_total=601400), count_event(400000, 900, thread_total=601400)]
        )
        first = self.emit("UserPromptSubmit")
        self.assertTrue(first)
        parsed = json.loads(first)
        self.assertIn("HANDOFF", parsed["hookSpecificOutput"]["additionalContext"])
        self.assertIn("native", parsed["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(self.emit("UserPromptSubmit"), "")

    def test_first_prompt_of_a_session_stays_silent(self):
        self.write_events(session_start())
        self.assertEqual(self.emit("UserPromptSubmit"), "")

    def test_stale_sample_stays_silent(self):
        self.write_events(session_start() + [record_event(460000, 900), count_event(460000, 900)]
                          + [state_event("context_compacted", "2026-11-15T00:40:00.000Z")])
        self.assertEqual(self.emit("UserPromptSubmit"), "")

    def test_hook_log_exposes_window_source_without_content(self):
        log = os.path.join(self.project, ".handoff", ".state", "hook.log")
        self.plant_fixture()
        self.emit("UserPromptSubmit", log=log)
        rows = [json.loads(line) for line in open(log, "r", encoding="utf-8").read().splitlines() if line.strip()]
        last = rows[-1]
        self.assertEqual(last["window"], 475000)
        self.assertEqual(last["window_source"], "native")
        self.assertEqual(last["confidence"], "native")
        self.assertNotIn("prompt", last)

    def test_single_call_session_logs_ok_without_anomaly(self):
        # P3-C0: the second prompt of a one-call session must not read as an
        # anomaly. 23951 + 214 = 24165 equals its own cumulative total.
        log = os.path.join(self.project, ".handoff", ".state", "hook.log")
        self.write_events(session_start()
                          + [count_event(23951, 214, window=475000, thread_total=24165)])
        self.assertEqual(self.emit("UserPromptSubmit", log=log), "")
        with open(log, "r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle.read().splitlines() if line.strip()]
        last = rows[-1]
        self.assertEqual(last["tier"], "OK")
        self.assertEqual(last["tokens"], 24165)
        self.assertEqual(last["window"], 475000)
        self.assertEqual(last["window_source"], "native")

    def test_stop_is_silent_and_writes_no_handoff(self):
        self.plant_fixture()
        handoff_dir = os.path.join(self.project, ".handoff")
        before = sorted(os.listdir(handoff_dir))
        self.assertEqual(self.emit("Stop"), "")
        self.assertEqual(sorted(os.listdir(handoff_dir)), before)
        self.assertFalse(os.path.exists(os.path.join(self.project, ".handoff", SESSION)))


class SingleCallBoundaryTests(Sandbox):
    """P3-C0: a session's first model call legitimately equals its own total.

    Numbers come from the real P2 session's first call (input 23951, output 214,
    cumulative total 24165) — that is the exact shape the second
    ``UserPromptSubmit`` of a session sees.
    """

    FIRST_INPUT = 23951
    FIRST_OUTPUT = 214
    FIRST_TOTAL = 23951 + 214

    def test_count_shaped_single_call_is_native_not_anomaly(self):
        self.write_events(session_start()
                          + [count_event(self.FIRST_INPUT, self.FIRST_OUTPUT,
                                         window=475000, thread_total=self.FIRST_TOTAL)])
        measured = codex.measure(self.config, session_id=SESSION, home=self.home)
        usage = measured["usage"]
        self.assertEqual(measured["tokens"], self.FIRST_TOTAL)
        self.assertEqual(usage["thread_total"], self.FIRST_TOTAL)   # equality is expected here
        self.assertEqual(measured["occupancy_kind"], pressure.OCCUPANCY_LAST_CALL)
        result = pressure.evaluate(
            measured["tokens"], measured["window"], self.config,
            model=measured["model"], source=measured["source"],
            thread_total=usage["thread_total"], occupancy_kind=measured["occupancy_kind"],
        )
        self.assertEqual(result["tier"], pressure.TIER_OK)
        self.assertFalse(result["anomaly"])
        self.assertEqual(result["percent"], 5.1)
        self.assertEqual(measured["window_source"], "native")

    def test_record_shaped_single_call_is_not_anomaly(self):
        self.write_events(session_start()
                          + [record_event(self.FIRST_INPUT, self.FIRST_OUTPUT,
                                          thread_total=self.FIRST_TOTAL)])
        config = make_config(windows={"default": 475000, "by_model": {}})
        measured = codex.measure(config, session_id=SESSION, home=self.home)
        usage = measured["usage"]
        self.assertEqual(usage["turn_total"], self.FIRST_TOTAL)
        self.assertEqual(measured["occupancy_kind"], pressure.OCCUPANCY_LAST_CALL)
        result = pressure.evaluate(
            measured["tokens"], measured["window"], config,
            model=measured["model"], source=measured["source"],
            turn_total=usage["turn_total"], thread_total=usage["thread_total"],
            occupancy_kind=measured["occupancy_kind"],
        )
        self.assertEqual(result["tier"], pressure.TIER_OK)
        self.assertFalse(result["anomaly"])
        # The window here is configured, not native: labelled degraded, never native.
        self.assertEqual(measured["window_source"], "config")
        self.assertEqual(measured["confidence"], "degraded")

    def test_equality_without_provenance_stays_unknown(self):
        # Same numbers, no provenance marker: must stay UNKNOWN, never a guess.
        result = pressure.evaluate(self.FIRST_TOTAL, 475000, self.config,
                                   thread_total=self.FIRST_TOTAL)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertTrue(result["anomaly"])

    def test_provenance_never_licenses_occupancy_above_the_total(self):
        with self.assertRaises(pressure.CumulativeTokenError):
            pressure.evaluate(self.FIRST_TOTAL + 1, 475000, self.config,
                              thread_total=self.FIRST_TOTAL,
                              occupancy_kind=pressure.OCCUPANCY_LAST_CALL)

    def test_single_call_marker_does_not_suppress_a_real_warning(self):
        # 400000 occupancy in a 475000 window is 84.2%: the marker must not
        # turn a genuine HANDOFF into silence.
        result = pressure.evaluate(400000, 475000, self.config,
                                   thread_total=400000,
                                   occupancy_kind=pressure.OCCUPANCY_LAST_CALL)
        self.assertEqual(result["tier"], pressure.TIER_HANDOFF)
        self.assertFalse(result["anomaly"])


if __name__ == "__main__":
    unittest.main()
