"""Pressure policy tests: tiers, de-duplication, degradation, cumulative guard."""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from ahh import pressure
from ahh.config import Config, ConfigError, DEFAULT_CONFIG, load_config


def make_config(**overrides) -> Config:
    data = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, value in overrides.items():
        data[key] = value
    config = Config(data)
    config.validate()
    return config


class TierTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()

    def evaluate(self, tokens, window=100000, **kwargs):
        return pressure.evaluate(tokens, window, self.config, **kwargs)

    def test_30_percent_is_silent(self):
        result = self.evaluate(30000)
        self.assertEqual(result["tier"], pressure.TIER_OK)
        self.assertEqual(result["percent"], 30.0)
        self.assertEqual(result["notice"], "")

    def test_65_percent_enters_warn(self):
        result = self.evaluate(65000)
        self.assertEqual(result["tier"], pressure.TIER_WARN)
        self.assertIn("[AHH][WARN]", result["notice"])

    def test_75_percent_requests_handoff(self):
        result = self.evaluate(75000)
        self.assertEqual(result["tier"], pressure.TIER_HANDOFF)
        self.assertIn("save --task", result["notice"])

    def test_85_percent_enters_protection(self):
        result = self.evaluate(85000)
        self.assertEqual(result["tier"], pressure.TIER_PROTECT)
        self.assertIn("保护区间", result["notice"])

    def test_boundaries_are_inclusive(self):
        self.assertEqual(self.evaluate(64999)["tier"], pressure.TIER_OK)
        self.assertEqual(self.evaluate(65000)["tier"], pressure.TIER_WARN)
        self.assertEqual(self.evaluate(74999)["tier"], pressure.TIER_WARN)
        self.assertEqual(self.evaluate(75000)["tier"], pressure.TIER_HANDOFF)

    def test_missing_window_is_unknown_not_a_guess(self):
        result = pressure.evaluate(75000, None, self.config)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertIsNone(result["ratio"])
        self.assertEqual(result["source"], "UNKNOWN")

    def test_missing_tokens_is_unknown(self):
        result = pressure.evaluate(None, 100000, self.config)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)

    def test_estimated_source_is_visible(self):
        result = self.evaluate(80000, source=pressure.SOURCE_ESTIMATED)
        self.assertEqual(result["source"], "ESTIMATED")
        self.assertEqual(result["tier"], pressure.TIER_HANDOFF)

    def test_cumulative_total_is_not_accepted_as_occupancy(self):
        # Equality is ambiguous: a one-call thread legitimately matches its total.
        result = pressure.evaluate(11955987, 100000, self.config, turn_total=11955987)
        self.assertEqual(result["tier"], pressure.TIER_UNKNOWN)
        self.assertTrue(result["anomaly"])
        self.assertIsNone(result["percent"])

    def test_occupancy_above_a_cumulative_total_raises(self):
        # Occupancy can never exceed the cumulative total: that is impossible data.
        with self.assertRaises(pressure.CumulativeTokenError):
            pressure.evaluate(12000000, 100000, self.config, thread_total=11955987)

    def test_cumulative_guard_accepts_occupancy_below_totals(self):
        # Real shape from a Codex rollout: usage 182k, thread total 11.9M.
        result = pressure.evaluate(182662, 500000, self.config, turn_total=11955987, thread_total=11955987)
        self.assertEqual(result["tier"], pressure.TIER_OK)

    def test_per_model_thresholds(self):
        config = make_config(
            models={"small": {"context_window": 100000, "thresholds": {"warn": 0.7, "handoff": 0.8, "protect": 0.9}}}
        )
        self.assertEqual(pressure.evaluate(66000, 100000, config, model="small")["tier"], pressure.TIER_OK)
        self.assertEqual(pressure.evaluate(66000, 100000, config, model="other")["tier"], pressure.TIER_WARN)


class LatchTests(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_tier_notifies_once(self):
        latch = pressure.Latch(self.state_dir, "session-a", self.config)
        first = pressure.evaluate(76000, 100000, self.config)
        second = pressure.evaluate(77000, 100000, self.config)
        self.assertTrue(latch.consider(first))
        self.assertFalse(latch.consider(second))

    def test_tier_rise_notifies_again(self):
        latch = pressure.Latch(self.state_dir, "session-a", self.config)
        self.assertTrue(latch.consider(pressure.evaluate(76000, 100000, self.config)))
        self.assertFalse(latch.consider(pressure.evaluate(77000, 100000, self.config)))
        self.assertTrue(latch.consider(pressure.evaluate(87000, 100000, self.config)))

    def test_compaction_rearms(self):
        latch = pressure.Latch(self.state_dir, "session-a", self.config)
        latch.consider(pressure.evaluate(87000, 100000, self.config))
        self.assertFalse(latch.consider(pressure.evaluate(20000, 100000, self.config)))
        self.assertTrue(latch.consider(pressure.evaluate(66000, 100000, self.config)))

    def test_sessions_do_not_share_latch(self):
        a = pressure.Latch(self.state_dir, "session-a", self.config)
        b = pressure.Latch(self.state_dir, "session-b", self.config)
        self.assertTrue(a.consider(pressure.evaluate(76000, 100000, self.config)))
        self.assertTrue(b.consider(pressure.evaluate(76000, 100000, self.config)))

    def test_unknown_never_notifies(self):
        latch = pressure.Latch(self.state_dir, "session-a", self.config)
        self.assertFalse(latch.consider(pressure.evaluate(None, None, self.config)))


class ConfigTests(unittest.TestCase):
    def test_defaults_are_valid(self):
        config = make_config()
        self.assertEqual(config.thresholds_for(None)["handoff"], 0.75)

    def test_inverted_thresholds_are_rejected(self):
        with self.assertRaises(ConfigError):
            make_config(thresholds={"warn": 0.8, "handoff": 0.7, "protect": 0.9})

    def test_reset_above_warn_is_rejected(self):
        with self.assertRaises(ConfigError):
            make_config(latch={"reset_below": 0.7})

    def test_load_from_project_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, ".handoff"))
            path = os.path.join(tmp, ".handoff", "ahh.config.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"thresholds": {"warn": 0.5, "handoff": 0.6, "protect": 0.7}, "latch": {"reset_below": 0.4}}, handle)
            config = load_config(tmp)
            self.assertEqual(config.thresholds_for(None)["warn"], 0.5)
            self.assertEqual(config.path, path)


if __name__ == "__main__":
    unittest.main()
