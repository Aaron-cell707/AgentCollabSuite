"""UI logic without a window: project inspection, rows, detail text, gates."""

import json
import os
import re
import tempfile
import unittest

from ahh import protocol
from ahh.config import load_config
from ahh.store import Store
from ahh.ui import model


def make_project(root):
    os.makedirs(root, exist_ok=True)
    store = Store(root, load_config(root))
    return store


def draft(task_id="t1", **overrides):
    base = {
        "task_id": task_id,
        "title": "示例任务 %s" % task_id,
        "status": "PASS",
        "goal": ["把交接做得可复核"],
        "acceptance": ["verify rc=0"],
        "constraints": ["不要改协议", "不要自动投递"],
        "verified": [{"fact": "298 项测试通过", "evidence": ["E1"]}],
        "evidence": [{"id": "E1", "kind": "test", "ref": "python -m unittest", "result": "OK"}],
        "inferred": ["可能还要一轮"],
        "decisions": [{"decision": "复用 store", "rationale": "避免第二份实现"}],
        "changed_files": [],
        "tests": [{"command": "python -m unittest", "result": "OK", "evidence": "E1"}],
        "pending": ["写报告"],
        "blockers": ["[失败尝试] 试过 X — 失败原因：Y；结论：改走 Z"],
        "next_steps": ["先跑 verify（前提：环境可用）"],
        "reverify": ["body_hash 是否匹配"],
    }
    base.update(overrides)
    return base


class InspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "proj")

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_input_is_a_usage_error(self):
        info = model.inspect_project("")
        self.assertIn("请先选择", info["error"])
        self.assertFalse(info["initialized"])

    def test_missing_directory_reports_reason(self):
        info = model.inspect_project(os.path.join(self.tmp.name, "absent"))
        self.assertFalse(info["exists"])
        self.assertIn("目录不存在", info["error"])

    def test_plain_directory_is_not_initialised(self):
        os.makedirs(self.root)
        info = model.inspect_project(self.root)
        self.assertTrue(info["exists"])
        self.assertFalse(info["initialized"])
        self.assertIn("no .handoff", info["reason"])

    def test_initialised_project_counts_tasks(self):
        store = make_project(self.root)
        store.publish(draft())
        info = model.inspect_project(self.root)
        self.assertTrue(info["initialized"])
        self.assertEqual(info["task_count"], 1)
        self.assertEqual(info["error"], "")

    def test_inspection_creates_nothing(self):
        os.makedirs(self.root)
        model.inspect_project(self.root)
        self.assertEqual(os.listdir(self.root), [])


class RowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "proj")
        self.store = make_project(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_rows_expose_status_and_integrity_separately(self):
        self.store.publish(draft("alpha"))
        rows = model.task_rows(self.store)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["status"], "PASS")
        self.assertEqual(row["integrity"], "verified")
        self.assertEqual(row["integrity_label"], "VERIFIED")
        self.assertEqual(row["revision"], 1)
        self.assertTrue(row["generated_at"])

    def test_tampered_body_reports_failed_integrity_but_same_status(self):
        self.store.publish(draft("beta"))
        path = self.store.current_path("beta")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text.replace("把交接做得可复核", "把交接做得差不多"))
        rows = model.task_rows(self.store)
        row = [item for item in rows if item["task_id"] == "beta"][0]
        self.assertEqual(row["status"], "PASS", "status is the agent's self-assessment, not integrity")
        self.assertEqual(row["integrity"], "failed")
        self.assertEqual(row["integrity_label"], "FAILED")

    def test_legacy_file_without_body_hash_is_unverified(self):
        self.store.publish(draft("legacy"))
        path = self.store.current_path("legacy")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        meta = json.loads(re.search(r"```ahh-meta\n(.*?)\n```", text, re.S).group(1))
        meta.pop("body_hash")
        body = protocol.canonical_body(text)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "<!-- AHH/1 -->\n\n```ahh-meta\n%s\n```\n\n%s" % (
                    json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True), body))
        rows = model.task_rows(self.store)
        row = [item for item in rows if item["task_id"] == "legacy"][0]
        self.assertEqual(row["integrity"], "unverified")
        self.assertEqual(row["integrity_label"], "UNVERIFIED")

    def test_same_task_name_in_two_projects_stays_separate(self):
        self.store.publish(draft("shared", title="A 的交接"))
        other_root = os.path.join(self.tmp.name, "other")
        other = make_project(other_root)
        other.publish(draft("shared", title="B 的交接"))
        rows_a = model.task_rows(self.store)
        rows_b = model.task_rows(other)
        self.assertEqual([item["task_id"] for item in rows_a], ["shared"])
        self.assertEqual([item["task_id"] for item in rows_b], ["shared"])
        self.assertEqual(model.detail(self.store, "shared")["title"], "A 的交接")
        self.assertEqual(model.detail(other, "shared")["title"], "B 的交接")

    def test_rows_sort_newest_first(self):
        self.store.publish(draft("older"))
        import time
        time.sleep(0.02)
        self.store.publish(draft("newer"))
        rows = model.task_rows(self.store)
        self.assertEqual(rows[0]["task_id"], "newer")


class DetailTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "proj")
        self.store = make_project(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detail_separates_claims_from_facts(self):
        self.store.publish(draft("d1"))
        data = model.detail(self.store, "d1")
        text = model.render_detail_text(data)
        self.assertIn("重要约束与禁止操作", text)
        self.assertIn("不要自动投递", text)
        self.assertIn("原 Agent 的推断（未验证，不得当事实使用）", text)
        self.assertIn("已完成事项（原 Agent 声称已验证", text)
        self.assertIn("正文完整性", text)
        self.assertIn("未经验证的陈述", text)
        self.assertIn("body_hash", text)
        self.assertIn("不等于验收结果", text)

    def test_pass_status_always_carries_a_caveat(self):
        self.store.publish(draft("pass"))
        data = model.detail(self.store, "pass")
        self.assertIn("status=PASS 只是原 Agent 自评", " ".join(data["warnings"]))

    def test_tampered_detail_warns_loudly(self):
        self.store.publish(draft("bad"))
        path = self.store.current_path("bad")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text.replace("写报告", "已完成"))
        data = model.detail(self.store, "bad")
        self.assertEqual(data["integrity"]["state"], "failed")
        self.assertTrue(any("正文与摘要不一致" in item for item in data["warnings"]))

    def test_missing_task_raises(self):
        with self.assertRaises(FileNotFoundError):
            model.detail(self.store, "absent")

    def test_bad_task_id_is_rejected(self):
        with self.assertRaises(ValueError):
            model.detail(self.store, "../escape")

    def test_verify_lines_mark_unknown_as_not_pass(self):
        report = {"ok": True, "failed": 0, "integrity": "unverified",
                  "checks": [{"name": "body", "ok": True, "unverified": True, "detail": "legacy"}]}
        text = "\n".join(model.verify_lines(report))
        self.assertIn("[??]", text)
        self.assertIn("未通过", model.verify_lines({"ok": False, "failed": 1, "integrity": "failed",
                                                   "checks": [{"name": "body", "ok": False, "detail": "x"}]})[0])


class GateTests(unittest.TestCase):
    def test_four_levels_map_to_button_state(self):
        verified = model.gate_view("verified")
        self.assertTrue(verified["normal_allowed"])
        self.assertFalse(verified["diagnostic_allowed"])
        unverified = model.gate_view("unverified")
        self.assertTrue(unverified["normal_allowed"])
        self.assertEqual(unverified["tone"], "warn")
        not_verified = model.gate_view("not_verified")
        self.assertTrue(not_verified["normal_allowed"])
        self.assertFalse(not_verified["diagnostic_allowed"])
        failed = model.gate_view("failed")
        self.assertFalse(failed["normal_allowed"])
        self.assertTrue(failed["diagnostic_allowed"])

    def test_hints_never_promise_authentication(self):
        self.assertNotIn("来源已认证", model.gate_view("verified")["note"].replace("不代表来源已认证", ""))
        self.assertIn("不代表来源已认证", model.gate_view("verified")["note"])

    def test_export_summary_uses_core_labels(self):
        result = {"revision": 3, "format": "full", "target": "codex",
                  "gate": {"level": "unverified", "label": "UNVERIFIED（legacy）"}}
        self.assertIn("UNVERIFIED", model.summarize_export(result))
        self.assertIn("修订 3", model.summarize_export(result))


class InputTests(unittest.TestCase):
    def test_safe_filename_rules(self):
        self.assertEqual(model.safe_filename("handoff"), "handoff.md")
        for bad in ("", "../x.md", "a/b.md", "a\\b.md", "..", ".hidden"):
            with self.assertRaises(ValueError):
                model.safe_filename(bad)
        self.assertEqual(model.safe_filename("中文 名称.md"), "中文 名称.md")

    def test_note_length_limit(self):
        self.assertEqual(model.normalize_note("  a \r\n b  "), "a\n b")
        with self.assertRaises(ValueError):
            model.normalize_note("x" * 20001)


class FreshnessTests(unittest.TestCase):
    """The UI must not grow its own verdict implementation."""

    def test_ui_does_not_hash_or_parse_meta_itself(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("model.py", "app.py", "recent.py"):
            path = os.path.join(here, "ahh", "ui", name)
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            self.assertNotIn("import hashlib", text, name)
            self.assertNotIn("content_digest", text, name)
            self.assertNotIn("body_hash(", text, name)

    def test_ui_does_not_open_network_or_child_processes(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        banned = ("subprocess", "http.client", "import socket", "urllib.request")
        for name in ("model.py", "app.py", "recent.py"):
            path = os.path.join(here, "ahh", "ui", name)
            with open(path, "r", encoding="utf-8") as handle:
                text = handle.read()
            for token in banned:
                self.assertNotIn(token, text, "%s in %s" % (token, name))

    def test_ui_has_no_historical_thread_write_calls(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(here, "ahh", "ui", "app.py"), "r", encoding="utf-8") as handle:
            text = handle.read()
        for token in ("thread/resume", "turn/start", "thread/start"):
            self.assertNotIn(token, text, "the manual relay must not send RPC writes")


class ManualRelayTests(unittest.TestCase):
    """Presentation for the human-confirmed relay; no send is implied."""

    def test_target_labels_and_codes_round_trip(self):
        for code in ("generic", "codex", "doubao"):
            self.assertEqual(model.target_code(model.target_label(code)), code)
        self.assertEqual(model.target_code("未知"), "generic")

    def test_codex_listed_target_is_an_identifier_only(self):
        binding = model.target_binding("Codex", "", {"id": "abc", "cwd": r"E:\p"})
        self.assertEqual(binding["kind"], "codex_listed")
        self.assertEqual(binding["id"], "abc")
        for phrase in ("只读列表", "不会 resume", "手动打开"):
            self.assertIn(phrase, binding["text"])

    def test_typed_codex_id_never_pretends_it_can_open_it(self):
        binding = model.target_binding("Codex", "manual-id", None)
        self.assertEqual(binding["kind"], "codex_manual_id")
        self.assertIn("无法打开或控制", binding["text"])
        self.assertIn("没有 Deep Link", binding["text"])

    def test_doubao_and_generic_targets_are_manual(self):
        doubao = model.target_binding("豆包", "某个对话", None)
        self.assertEqual(doubao["kind"], "doubao_manual")
        self.assertIn("不读取、不发送", doubao["text"])
        generic = model.target_binding("通用", "", None)
        self.assertEqual(generic["kind"], "generic_manual")
        self.assertIn("手动粘贴", generic["text"])

    def test_manual_states_never_claim_delivery(self):
        prepared = model.manual_state_text("prepared", revision=2, gate_level="verified")
        copied = model.manual_state_text("copied", revision=2, gate_level="verified")
        exported = model.manual_state_text("exported", revision=2, gate_level="verified",
                                           path=r"E:\out\x.md")
        confirmed = model.manual_state_text("confirmed", revision=2, gate_level="verified")
        for text in (prepared, copied, exported):
            self.assertIn("未送达", text)
        self.assertIn("未验证目标", confirmed)
        for text in (prepared, copied, exported, confirmed):
            self.assertNotIn("已送达", text)
        self.assertIn("尚未准备", model.manual_state_text("none"))

    def test_flow_summary_shows_the_whole_chain(self):
        text = model.flow_summary(source="abc", brief_ready=True, task_id="t1",
                                   revision=2, gate_level="verified",
                                   target="Codex@abc", manual_stage="copied")
        for part in ("来源 abc", "已生成", "t1 r2", "VERIFIED", "Codex@abc", "已复制"):
            self.assertIn(part, text)

    def test_preview_problem_detects_a_new_revision_or_new_bytes(self):
        build = {"revision": 1, "source_sha256": "aa"}
        self.assertEqual(model.preview_problem(build, {"revision": 1, "raw_sha256": "aa"}), "")
        changed = model.preview_problem(build, {"revision": 2, "raw_sha256": "bb"})
        self.assertIn("过期", changed)
        self.assertIn("r2", changed)
        self.assertIn("重新预览", changed)


if __name__ == "__main__":
    unittest.main()
