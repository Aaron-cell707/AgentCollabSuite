"""Recent-project list: a small JSON file, tolerant of every failure mode."""

import json
import os
import tempfile
import unittest

from ahh.ui import recent


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.path = recent.default_path(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_is_empty(self):
        self.assertEqual(recent.load(self.path), [])

    def test_path_lives_under_ahh_state_of_the_repo(self):
        self.assertEqual(
            os.path.normcase(self.path),
            os.path.normcase(os.path.join(os.path.abspath(self.repo), ".ahh", recent.FILE_NAME)),
        )

    def test_remember_persists_newest_first(self):
        first = os.path.join(self.repo, "alpha")
        second = os.path.join(self.repo, "beta")
        recent.remember(self.path, first)
        items = recent.remember(self.path, second)
        self.assertEqual(items, [os.path.abspath(second), os.path.abspath(first)])
        self.assertEqual(recent.load(self.path), items)

    def test_remember_is_idempotent_and_moves_to_front(self):
        first = os.path.join(self.repo, "alpha")
        second = os.path.join(self.repo, "beta")
        recent.remember(self.path, first)
        recent.remember(self.path, second)
        items = recent.remember(self.path, first.upper() if os.name == "nt" else first)
        self.assertEqual(len(items), 2)
        self.assertEqual(os.path.normcase(items[0]), os.path.normcase(os.path.abspath(first)))

    def test_cap_is_enforced(self):
        for index in range(14):
            recent.remember(self.path, os.path.join(self.repo, "p%02d" % index), max_entries=10)
        self.assertEqual(len(recent.load(self.path)), 10)
        self.assertTrue(recent.load(self.path)[0].endswith("p13"))

    def test_forget_removes_record_only(self):
        target = os.path.join(self.repo, "gamma")
        os.makedirs(target, exist_ok=True)
        recent.remember(self.path, target)
        remaining = recent.forget(self.path, target)
        self.assertEqual(remaining, [])
        self.assertTrue(os.path.isdir(target), "forget must not touch the project directory")

    def test_corrupt_and_misshapen_files_degrade_to_empty(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        self.assertEqual(recent.load(self.path), [])
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump({"projects": "not-a-list"}, handle)
        self.assertEqual(recent.load(self.path), [])
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump([1, None, "", "  ", "ok"], handle)
        self.assertEqual(recent.load(self.path), ["ok"])

    def test_unwritable_location_does_not_raise(self):
        blocker = os.path.join(self.repo, "file-not-dir")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("x")
        path = os.path.join(blocker, "nested", recent.FILE_NAME)
        items = recent.remember(path, os.path.join(self.repo, "alpha"))
        self.assertEqual(len(items), 1)
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
