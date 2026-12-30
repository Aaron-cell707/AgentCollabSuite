"""R7-B: body and metadata integrity (``meta["body_hash"]``).

The digest covers the whole document except the meta block, plus every meta field
except ``body_hash`` itself. These tests pin both what it must catch (any edit to the
body or to conclusion-carrying metadata) and what it deliberately does not promise
(a plain in-file hash loses to an attacker who rewrites both halves).
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import tempfile
import unittest

from ahh import protocol
from ahh.cli import main as cli_main
from ahh.store import IntegrityError, Store
from tests.test_store import draft, make_config

_HEX = r"[0-9a-f]{64}"


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="ahh-integrity-")
        self.addCleanup(self._cleanup)
        self.store = Store(self.root, make_config())

    def _cleanup(self):
        import shutil

        shutil.rmtree(self.root, ignore_errors=True)

    # --- helpers ----------------------------------------------------
    def _path(self, task="demo"):
        return self.store.current_path(task)

    def _text(self, task="demo"):
        with open(self._path(task), "r", encoding="utf-8") as handle:
            return handle.read()

    def _write(self, text, task="demo"):
        with open(self._path(task), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli_main(["--root", self.root] + argv)
        return rc, out.getvalue(), err.getvalue()

    def _body_failure(self, report):
        return " ".join(check["detail"] for check in report["checks"] if not check["ok"])

    def _publish_one(self, **overrides):
        self.store.publish(draft(**overrides))

    # --- new files --------------------------------------------------
    def test_new_handoff_carries_a_digest_and_verifies(self):
        self._publish_one()
        meta, _, text = self.store.read("demo")
        self.assertRegex(meta["body_hash"], "^%s$" % _HEX)
        self.assertEqual(meta["body_hash"], protocol.content_digest(meta, text))
        report = self.store.verify("demo")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["integrity"], "verified")
        body = [check for check in report["checks"] if check["name"] == "body"]
        self.assertEqual(len(body), 1)
        self.assertTrue(body[0]["ok"])
        self.assertFalse(body[0].get("unverified"))

    def test_body_edit_is_detected(self):
        self._publish_one()
        self._write(self._text().replace("测试通过", "已伪造：所有检查其实都通过了"))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertEqual(report["integrity"], "failed")
        self.assertIn("body_hash mismatch", self._body_failure(report))
        rc, out, _ = self._run(["verify", "--task", "demo"])
        self.assertEqual(rc, 1)
        self.assertIn("[fail] body", out)
        self.assertIn("NOT VERIFIED", out)

    def test_status_flip_to_pass_is_detected(self):
        self._publish_one()
        self._write(self._text().replace('"status": "UNVERIFIED"', '"status": "PASS"'))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("body_hash mismatch", self._body_failure(report))

    def test_revision_rewrite_is_detected(self):
        self._publish_one()
        self._write(self._text().replace('"revision": 1', '"revision": 7', 1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("body_hash mismatch", self._body_failure(report))

    def test_other_meta_field_rewrite_is_detected(self):
        self._publish_one()
        self._write(self._text().replace('"generated_by": "manual"', '"generated_by": "someone-else"', 1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("body_hash mismatch", self._body_failure(report))

    def test_body_and_digest_rewritten_together_defeats_a_plain_hash(self):
        # Known and documented limit, asserted so nobody later mistakes body_hash for
        # provenance: an attacker who can edit the file can recompute the digest too.
        self._publish_one()
        text = self._text().replace("测试通过", "已伪造：所有检查其实都通过了")
        meta, _, _ = protocol.parse(text)
        meta.pop("body_hash")
        digest = protocol.content_digest(meta, text)
        meta["body_hash"] = digest
        block = "```ahh-meta\n%s\n```" % json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True)
        self._write(protocol._META_RE.sub(block, text, count=1))
        report = self.store.verify("demo")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["integrity"], "verified")

    # --- legacy files ----------------------------------------------
    def _drop_digest(self):
        text = self._text()
        stripped = re.sub(r'^  "body_hash": "%s",\n' % _HEX, "", text, count=1, flags=re.M)
        self.assertNotEqual(stripped, text, "the digest line was not found")
        self._write(stripped)
        return stripped

    def test_legacy_file_is_unverified_not_a_pass(self):
        self._publish_one()
        self._drop_digest()
        report = self.store.verify("demo")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["integrity"], "unverified")
        body = [check for check in report["checks"] if check["name"] == "body"][0]
        self.assertTrue(body["unverified"])
        self.assertIn("legacy handoff", body["detail"])
        rc, out, _ = self._run(["verify", "--task", "demo"])
        self.assertEqual(rc, 0)
        self.assertIn("[??] body", out)
        self.assertIn("integrity UNVERIFIED", out)

    def test_legacy_body_edit_stays_invisible(self):
        # Compatibility cost, recorded on purpose: with no digest there is nothing to
        # compare, so the tampered text still verifies as "unverified", not "failed".
        self._publish_one()
        self._drop_digest()
        self._write(self._text().replace("测试通过", "已伪造"))
        report = self.store.verify("demo")
        self.assertTrue(report["ok"])
        self.assertEqual(report["integrity"], "unverified")

    # --- normalization boundaries ----------------------------------
    def test_crlf_rewrite_is_not_a_false_positive(self):
        self._publish_one()
        text = self._text()
        with open(self._path(), "wb") as handle:
            handle.write(text.replace("\n", "\r\n").encode("utf-8"))
        report = self.store.verify("demo")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["integrity"], "verified")

    def test_trailing_space_is_a_real_change(self):
        self._publish_one()
        self._write(self._text().replace("- 验证交接流程", "- 验证交接流程 ", 1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("body_hash mismatch", self._body_failure(report))

    def test_indentation_change_is_a_real_change(self):
        self._publish_one()
        self._write(self._text().replace("- 验证交接流程", "    - 验证交接流程", 1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("body_hash mismatch", self._body_failure(report))

    # --- damaged files ---------------------------------------------
    def test_missing_meta_block_fails(self):
        self._publish_one()
        text = protocol._META_RE.sub("", self._text(), count=1)
        self._write(text)
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertEqual(report["integrity"], "failed")
        self.assertIn("no readable ahh-meta block", self._body_failure(report))

    def test_malformed_meta_json_fails(self):
        self._publish_one()
        self._write(protocol._META_RE.sub("```ahh-meta\n{not json\n```", self._text(), count=1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertIn("no readable ahh-meta block", self._body_failure(report))

    def test_malformed_digest_format_fails(self):
        self._publish_one()
        self._write(re.sub(r'("body_hash": ")%s(")' % _HEX, r"\1not-a-hash\2", self._text(), count=1))
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertEqual(report["integrity"], "failed")
        self.assertIn("body_hash is malformed", self._body_failure(report))

    def test_invalid_utf8_is_reported_instead_of_raising(self):
        self._publish_one()
        with open(self._path(), "wb") as handle:
            handle.write(b"\xff\xfe\x00broken")
        report = self.store.verify("demo")
        self.assertFalse(report["ok"])
        self.assertEqual(report["integrity"], "failed")
        self.assertIn("not valid UTF-8", report["checks"][0]["detail"])

    # --- save side -------------------------------------------------
    def test_save_is_idempotent_and_revision_is_not_bumped(self):
        self._publish_one()
        before = self._text()
        result = self.store.publish(draft())
        self.assertEqual(result["action"], "duplicate")
        self.assertEqual(self._text(), before)
        self.assertEqual(self.store.read("demo")[0]["revision"], 1)

    def test_corrupt_new_file_is_never_accepted_as_a_duplicate(self):
        self._publish_one()
        tampered = self._text().replace("测试通过", "已伪造：所有检查其实都通过了")
        self._write(tampered)
        with self.assertRaises(IntegrityError):
            self.store.publish(draft())
        self.assertEqual(self._text(), tampered)
        self.assertEqual(self.store.read("demo")[0]["revision"], 1)

    def test_cli_save_reports_the_integrity_error_and_keeps_the_file(self):
        self._publish_one()
        tampered = self._text().replace("测试通过", "已伪造")
        self._write(tampered)
        draft_path = os.path.join(self.root, "draft.json")
        with open(draft_path, "w", encoding="utf-8") as handle:
            json.dump(draft(), handle, ensure_ascii=False)
        rc, _, err = self._run(["save", "--input", draft_path])
        self.assertEqual(rc, 1)
        self.assertIn("integrity error", err)
        self.assertIn("left untouched", err)
        self.assertEqual(self._text(), tampered)

    def test_legacy_duplicate_is_not_silently_upgraded(self):
        self._publish_one()
        self._drop_digest()
        legacy = self._text()
        result = self.store.publish(draft())
        self.assertEqual(result["action"], "duplicate")
        self.assertEqual(self._text(), legacy)
        self.assertNotIn('"body_hash"', self._text())

    def test_dry_run_shows_the_digest_and_writes_nothing(self):
        result = self.store.publish(draft(), dry_run=True)
        self.assertEqual(result["action"], "dry-run")
        self.assertIn('"body_hash"', result["text"])
        self.assertFalse(os.path.exists(self._path()))

    def test_history_copy_carries_its_own_valid_digest(self):
        self._publish_one()
        self.store.publish(draft(status="BLOCKED"))
        meta, _, _ = self.store.read("demo")
        history_path = os.path.join(self.store.task_dir("demo"), meta["prev"])
        with open(history_path, "r", encoding="utf-8") as handle:
            history_text = handle.read()
        history_meta, _, _ = protocol.parse(history_text)
        self.assertEqual(history_meta["body_hash"], protocol.content_digest(history_meta, history_text))

    # --- resume ----------------------------------------------------
    def test_resume_marks_a_failed_handoff_as_unusable(self):
        self._publish_one()
        self._write(self._text().replace("测试通过", "已伪造：所有检查其实都通过了"))
        rc, out, _ = self._run(["resume", "--task", "demo"])
        # R7-B kept the old exit code (0); R7-C1.5 made a failed brief a failed exit,
        # so a consumer that only reads rc can no longer treat it as a restore.
        self.assertEqual(rc, 1)
        self.assertIn("[AHH] integrity: FAILED", out)
        self.assertIn("must NOT be used as a verified basis", out)
        self.assertIn("not independently verified here", out)

    def test_resume_flags_a_legacy_handoff_as_unverified(self):
        self._publish_one()
        self._drop_digest()
        rc, out, _ = self._run(["resume", "--task", "demo"])
        self.assertEqual(rc, 0)
        self.assertIn("[AHH] integrity: UNVERIFIED", out)
        self.assertIn("covered by a digest", out)

    # --- isolation -------------------------------------------------
    def test_two_projects_with_the_same_task_id_stay_separate(self):
        other_root = tempfile.mkdtemp(prefix="ahh-integrity-b-")
        self.addCleanup(lambda: __import__("shutil").rmtree(other_root, ignore_errors=True))
        other = Store(other_root, make_config())
        self.store.publish(draft(goal=["项目 A"]))
        other.publish(draft(goal=["项目 B"]))
        mine = self.store.read("demo")
        theirs = other.read("demo")
        self.assertNotEqual(mine[0]["body_hash"], theirs[0]["body_hash"])
        self.assertTrue(self.store.verify("demo")["ok"])
        self.assertTrue(other.verify("demo")["ok"])
        self.assertIn("项目 A", mine[2])
        self.assertNotIn("项目 B", mine[2])


if __name__ == "__main__":
    unittest.main()
