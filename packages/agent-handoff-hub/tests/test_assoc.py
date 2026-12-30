"""R8-B1: the optional session association record.

The record exists so a session ID learned *after* a save can be shown without
rewriting ``CURRENT.md`` (which would break ``body_hash``). It is explicitly not an
identity proof, so these tests also pin that it never claims to be one.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from ahh import assoc
from ahh.store import Store
from tests.test_store import draft, make_config


class AssocTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh assoc 测试 ")
        self.root = os.path.join(self.tmp, "proj")
        os.makedirs(self.root)
        self.store = Store(self.root, make_config(keep_history=5))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_record_and_lookup_roundtrip(self):
        entry = assoc.record(self.store, "demo", 2, source_agent="codex", session="sess-abcdef123456")
        self.assertEqual(entry["revision"], 2)
        self.assertEqual(entry["project_root"], self.root)
        self.assertEqual(entry["authentication"], "none")
        found = assoc.lookup(self.store, "demo", 2)
        self.assertEqual(found["session"], "sess-abcdef123456")
        self.assertEqual(found["authentication"], "none")

    def test_lookup_is_revision_exact(self):
        assoc.record(self.store, "demo", 1, session="sess-old")
        self.assertIsNone(assoc.lookup(self.store, "demo", 2))
        self.assertEqual(assoc.lookup(self.store, "demo", 1)["session"], "sess-old")

    def _entries(self):
        with open(assoc.path(self.store), encoding="utf-8") as handle:
            return json.load(handle)["entries"]

    def test_re_recording_the_same_revision_replaces_it(self):
        assoc.record(self.store, "demo", 1, session="sess-old")
        assoc.record(self.store, "demo", 1, session="sess-new")
        self.assertEqual(assoc.lookup(self.store, "demo", 1)["session"], "sess-new")
        self.assertEqual(len([e for e in self._entries() if e["task_id"] == "demo"]), 1)

    def test_empty_record_is_not_written(self):
        assoc.record(self.store, "demo", 1)
        self.assertFalse(os.path.isfile(assoc.path(self.store)))

    def test_entries_are_capped(self):
        for revision in range(1, assoc.MAX_ENTRIES + 5):
            assoc.record(self.store, "demo", revision, session="sess-%04d" % revision)
        self.assertLessEqual(len(self._entries()), assoc.MAX_ENTRIES)
        self.assertEqual(assoc.lookup(self.store, "demo", assoc.MAX_ENTRIES + 4)["session"],
                         "sess-%04d" % (assoc.MAX_ENTRIES + 4))

    def test_corrupt_file_degrades_to_no_record(self):
        os.makedirs(self.store.state_dir, exist_ok=True)
        with open(assoc.path(self.store), "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertIsNone(assoc.lookup(self.store, "demo", 1))

    def test_bad_task_id_is_refused(self):
        with self.assertRaises(ValueError):
            assoc.record(self.store, "../escape", 1, session="s")

    def test_recording_does_not_touch_current_md(self):
        self.store.publish(draft(), generated_by="codex", session="sess-in-meta")
        path = self.store.current_path("demo")
        with open(path, "rb") as handle:
            before = handle.read()
        assoc.record(self.store, "demo", 1, session="sess-later")
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), before)


class IntegrityReportParityTests(unittest.TestCase):
    """One digest implementation: verify and the export reader must agree."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh parity ")
        self.store = Store(self.tmp, make_config(keep_history=5))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_report_matches_verify(self):
        self.store.publish(draft(), generated_by="codex")
        meta, _, text = self.store.read("demo")
        report = self.store.verify("demo")
        state, check = Store.integrity_report(meta, text)
        self.assertEqual(state, report["integrity"])
        body = [item for item in report["checks"] if item["name"] == "body"][0]
        self.assertEqual(check["detail"], body["detail"])

    def test_report_flags_a_tampered_text(self):
        self.store.publish(draft(), generated_by="codex")
        meta, _, text = self.store.read("demo")
        state, check = Store.integrity_report(meta, text.replace("验证交接流程", "伪造"))
        self.assertEqual(state, "failed")
        self.assertIn("body_hash mismatch", check["detail"])


if __name__ == "__main__":
    unittest.main()
