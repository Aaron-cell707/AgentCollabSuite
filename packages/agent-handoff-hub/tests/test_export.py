"""R8-B1: Markdown export of a saved handoff (``ahh export``).

These tests pin the parts that would silently rot: the gate (verified / unverified /
not verified / failed), the fixed-source guarantee, the fact that an export is not a
second ``CURRENT.md``, and that facts and historical assertions stay separated.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unittest
from unittest import mock

from ahh import export, protocol
from ahh.store import Store
from tests.test_store import draft, make_config

TOKEN = "sk-abcdefghijklmnopqrstuvwxyz012345"


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh export 测试 ")
        self.root = os.path.join(self.tmp, "项目 空格 路径")
        os.makedirs(self.root)
        self.out = os.path.join(self.tmp, "导出 目录")
        with open(os.path.join(self.root, "note.txt"), "w", encoding="utf-8") as handle:
            handle.write("stable\n")
        self.config = make_config(keep_history=5)
        self.store = Store(self.root, self.config)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # --- helpers -----------------------------------------------------
    def _publish(self, store=None, **overrides):
        store = store or self.store
        payload = draft()
        payload["changed_files"] = ["note.txt"]
        payload.update(overrides)
        return store.publish(payload, generated_by="codex", session="sess-abcdef123456")

    def _current(self, store=None):
        return os.path.join((store or self.store).root, ".handoff", "demo", "CURRENT.md")

    def _read_current(self, store=None):
        with open(self._current(store), "r", encoding="utf-8") as handle:
            return handle.read()

    def _rewrite_meta(self, meta, store=None):
        text = self._read_current(store)
        block = "```ahh-meta\n%s\n```" % json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True)
        text = protocol._META_RE.sub(block, text, count=1)
        with open(self._current(store), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)

    def _make_legacy(self, store=None):
        """Drop body_hash, then add a line of body text: an R7-era file."""
        meta, _, text = (store or self.store).read("demo")
        meta.pop("body_hash", None)
        self._rewrite_meta(meta, store)
        with open(self._current(store), "a", encoding="utf-8") as handle:
            handle.write("\nlegacy note\n")

    def _tamper_body(self, store=None):
        text = self._read_current(store)
        with open(self._current(store), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text.replace("验证交接流程", "伪造：一切都通过了"))

    # --- verified path ------------------------------------------------
    def test_verified_full_export_contains_every_required_element(self):
        self._publish()
        result = export.build(self.store, "demo", fmt="full", target="generic")
        text = result["text"]
        self.assertEqual(result["gate"]["level"], "verified")
        for needle in (
            self.root,               # 来源项目
            "任务：`demo`",          # 任务
            "修订 1",                # revision
            "body_hash",
            "sess-abcdef123456",     # 来源会话（未认证）
            "原生成时间",
            "导出时间",
            "验收标准",
            "已验证事实",
            "历史断言",
            "约束与禁止",
            "待完成",
            "接手须知",
            "integrity",
        ):
            self.assertIn(needle, text, "missing %r" % needle)
        self.assertIn("note.txt", text)  # 本地证据路径
        self.assertEqual(result["revision"], 1)

    def test_export_is_not_a_second_current_md(self):
        self._publish()
        text = export.build(self.store, "demo")["text"]
        meta, sections, _ = protocol.parse(text)
        self.assertEqual(meta, {})
        self.assertEqual(sections, {})
        self.assertNotIn("```ahh-meta", text)
        self.assertTrue(text.startswith("<!-- AHH-EXPORT v1"))

    def test_three_formats_differ_but_share_the_verdict(self):
        self._publish()
        full = export.build(self.store, "demo", fmt="full")["text"]
        lite = export.build(self.store, "demo", fmt="lite")["text"]
        audit = export.build(self.store, "demo", fmt="audit")["text"]
        self.assertLess(len(lite), len(full))
        self.assertGreater(len(audit), len(full))
        for text in (full, lite, audit):
            self.assertIn("VERIFIED", text)
            self.assertIn("不构成来源认证", text)

    def test_audit_lists_checks_and_history(self):
        self._publish()
        self._publish(goal=["第二版目标"])
        audit = export.build(self.store, "demo", fmt="audit")["text"]
        self.assertIn("[ok] structure", audit)
        self.assertIn("[ok] body", audit)
        self.assertIn("历史修订", audit)
        self.assertIn("-r1.md", audit)

    def test_target_footers_are_specific(self):
        self._publish()
        codex = export.build(self.store, "demo", target="codex")["text"]
        doubao = export.build(self.store, "demo", target="doubao")["text"]
        plain = export.build(self.store, "demo", target="generic")["text"]
        self.assertIn("resume --task demo", codex)
        self.assertIn("没有会话监测", doubao)
        self.assertIn("不假设目标宿主", plain)

    # --- writing ------------------------------------------------------
    def test_write_refuses_to_overwrite_and_honours_the_flag(self):
        self._publish()
        result = export.build(self.store, "demo")
        path = export.write(result, self.out)
        self.assertTrue(os.path.isfile(path))
        self.assertIn("未覆盖", str(self._raised(export.write, result, self.out)))
        path2 = export.write(result, self.out, overwrite=True)
        self.assertEqual(path, path2)

    def _raised(self, func, *args, **kwargs):
        with self.assertRaises(export.ExportError) as caught:
            func(*args, **kwargs)
        return caught.exception

    def _read_bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def test_exported_file_is_plain_utf8_markdown(self):
        self._publish()
        path = export.write(export.build(self.store, "demo"), self.out)
        raw = self._read_bytes(path)
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))  # no BOM: portable readers
        self.assertNotIn(b"\x00", raw)
        text = raw.decode("utf-8")
        self.assertTrue(text.endswith("\n"))
        self.assertGreater(text.count("\n## "), 3)

    def test_note_appears_in_export_and_never_touches_current_md(self):
        self._publish()
        before = self._read_bytes(self._current())
        result = export.build(self.store, "demo", note="这是导出时补的说明\n第二行")
        self.assertIn("> 这是导出时补的说明", result["text"])
        export.write(result, self.out)
        self.assertEqual(self._read_bytes(self._current()), before)

    # --- gate ---------------------------------------------------------
    def test_legacy_handoff_exports_with_a_prominent_warning(self):
        self._publish()
        self._make_legacy()
        result = export.build(self.store, "demo")
        self.assertEqual(result["gate"]["level"], "unverified")
        self.assertIn("UNVERIFIED", result["text"])
        self.assertIn("缺少 body_hash", result["text"])
        self.assertTrue(result["filename"].startswith("demo-r1-"))

    def test_integrity_failure_only_yields_diagnostic_material(self):
        self._publish()
        self._tamper_body()
        with self.assertRaises(export.GateBlocked) as caught:
            export.build(self.store, "demo")
        self.assertIn("不能生成普通可信交接", str(caught.exception))
        diagnostic = export.build(self.store, "demo", diagnostic=True)
        self.assertEqual(diagnostic["format"], "audit")
        self.assertTrue(diagnostic["filename"].startswith("QUARANTINE-"))
        self.assertIn("DIAGNOSTIC ONLY", diagnostic["text"])
        self.assertIn("诊断说明", diagnostic["text"])

    def test_file_layer_failure_is_not_reported_as_verified(self):
        self._publish()
        with open(os.path.join(self.root, "note.txt"), "a", encoding="utf-8") as handle:
            handle.write("changed after the handoff\n")
        result = export.build(self.store, "demo")
        self.assertEqual(result["gate"]["level"], "not_verified")
        self.assertIn("NOT INDEPENDENTLY VERIFIED", result["text"])
        self.assertNotIn("**总体结论**：VERIFIED", result["text"])
        self.assertIn("changed since the handoff", result["text"])

    def test_post_processing_of_an_export_cannot_claim_verified(self):
        # A hand-written copy of the file must not be able to inherit the verdict,
        # because the verdict is text, not a signature. Asserted so nobody "fixes"
        # this into a claim of authenticity.
        self._publish()
        text = export.build(self.store, "demo")["text"]
        self.assertIn("不能证明的", text)
        self.assertIn("来源已认证", text)

    # --- fixed source -------------------------------------------------
    def test_source_changing_mid_export_aborts(self):
        self._publish()
        real = export.assess

        def mutate_then_assess(store, task_id, snap):
            with open(snap["path"], "a", encoding="utf-8") as handle:
                handle.write("\nedited during export\n")
            return real(store, task_id, snap)

        with mock.patch("ahh.export.assess", mutate_then_assess):
            with self.assertRaises(export.SourceChangedError):
                export.build(self.store, "demo", diagnostic=True)

    def test_source_changing_before_write_aborts(self):
        self._publish()
        result = export.build(self.store, "demo")
        with open(self._current(), "a", encoding="utf-8") as handle:
            handle.write("\nlate edit\n")
        with self.assertRaises(export.SourceChangedError):
            export.write(result, self.out)
        self.assertFalse(os.path.isdir(self.out) and os.listdir(self.out))

    # --- revisions ----------------------------------------------------
    def test_history_revision_can_be_exported_and_is_labelled(self):
        self._publish()
        self._publish(goal=["第二版目标"])
        result = export.build(self.store, "demo", revision=1)
        self.assertEqual(result["revision"], 1)
        self.assertIn("history 修订", result["text"])
        self.assertIn("验证交接流程", result["text"])
        self.assertIn("未执行文件层复核", result["text"])

    def test_missing_revision_is_an_explicit_error(self):
        self._publish()
        exc = self._raised(export.build, self.store, "demo", revision=4)
        self.assertIn("不存在修订 4", str(exc))
        self.assertIn("不会伪造旧版本", str(exc))

    def test_audit_says_so_when_no_history_exists(self):
        self._publish()
        audit = export.build(self.store, "demo", fmt="audit")["text"]
        self.assertIn("- (none)", audit)

    # --- sensitive material --------------------------------------------
    def test_secret_patterns_block_by_default_and_can_be_accepted(self):
        self._publish()
        text = self._read_current().replace("- 验证交接流程", "- 验证交接流程 %s" % TOKEN)
        with open(self._current(), "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        meta, _, _ = self.store.read("demo")
        meta.pop("body_hash", None)
        self._rewrite_meta(meta)
        with self.assertRaises(export.ExportError) as caught:
            export.build(self.store, "demo")
        self.assertIn("疑似密钥", str(caught.exception))
        self.assertNotIn(TOKEN, str(caught.exception))  # never echo the secret
        accepted = export.build(self.store, "demo", allow_sensitive=True)
        self.assertIn(TOKEN, accepted["text"])
        self.assertTrue(accepted["sensitive_hits"])

    def test_sensitive_file_paths_are_warned_not_silently_included(self):
        os.makedirs(os.path.join(self.root, "config"))
        with open(os.path.join(self.root, "config", "credentials.json"), "w", encoding="utf-8") as handle:
            handle.write("{}\n")
        self._publish(changed_files=["note.txt", "config/credentials.json"])
        result = export.build(self.store, "demo")
        self.assertTrue(any("疑似敏感文件" in item for item in result["warnings"]))
        self.assertIn("仅提示，不构成全面脱敏", result["text"])

    def test_absolute_paths_outside_the_project_are_marked_local_only(self):
        self._publish(evidence=[
            {"id": "E1", "kind": "file", "ref": os.path.join(self.tmp, "elsewhere.txt"), "result": "seeded"},
        ])
        result = export.build(self.store, "demo")
        self.assertTrue(any("项目根之外" in item for item in result["warnings"]))
        self.assertIn("仅在本机有效", result["text"])

    # --- isolation -----------------------------------------------------
    def test_same_task_id_in_another_project_is_never_read(self):
        other_root = os.path.join(self.tmp, "另一个 项目")
        os.makedirs(other_root)
        with open(os.path.join(other_root, "note.txt"), "w", encoding="utf-8") as handle:
            handle.write("OTHER-ONLY\n")
        other = Store(other_root, make_config(keep_history=5))
        payload = draft(title="另一个项目的任务")
        payload["changed_files"] = ["note.txt"]
        other.publish(payload)
        self._publish(title="本项目的任务")
        result = export.build(self.store, "demo")
        self.assertIn("本项目的任务", result["text"])
        self.assertNotIn("另一个项目的任务", result["text"])
        self.assertNotIn("OTHER-ONLY", result["text"])

    def test_missing_handoff_is_reported_without_inventing_one(self):
        exc = self._raised(export.build, self.store, "demo")
        self.assertIn("没有已保存的交接", str(exc))
        self.assertFalse(os.path.isdir(self.out))

    def test_invalid_format_and_target_are_refused(self):
        self._publish()
        self._raised(export.build, self.store, "demo", fmt="pretty")
        self._raised(export.build, self.store, "demo", target="chatgpt")

    # --- R8-E: current route vs historical plan ------------------------
    def test_route_section_separates_current_destination_from_the_old_goal(self):
        self._publish(goal=["把交接投递到一个全新的 Codex 会话"])
        result = export.build(
            self.store, "demo", target="codex", target_agent="Codex",
            target_session="01abc-target", target_session_origin="listed",
            target_session_cwd=self.root, handoff_method="manual_paste")
        text = result["text"]
        self.assertIn("## 1. 当前路由", text)
        self.assertIn("## 2. 来源信息", text)
        self.assertIn("目标会话：`01abc-target`", text)
        self.assertIn("手动粘贴", text)
        self.assertIn("不是原 Agent 撰写的正文", text)
        self.assertIn("以本节为准", text)
        # the old plan is kept where the source agent wrote it, untouched
        self.assertIn("全新的 Codex 会话", text)
        self.assertIn("历史意图", text)
        self.assertEqual(result["route"]["session_id"], "01abc-target")
        self.assertEqual(result["route"]["session_origin"], "listed")
        self.assertTrue(any("不一致" in item for item in result["route_warnings"]))

    def test_no_session_is_not_fabricated(self):
        self._publish()
        result = export.build(self.store, "demo", target="codex", handoff_method="manual_paste")
        self.assertEqual(result["route"]["session_id"], "")
        self.assertIn("未指定（AHH 不编造会话 ID", result["text"])
        self.assertNotIn("目标会话：`", result["text"])

    # --- R8-P1: the delivery instruction follows the route --------------
    def _codex_export(self, **kwargs):
        self._publish()
        return export.build(self.store, "demo", target="codex", **kwargs)["text"]

    def test_existing_session_footer_says_hand_it_to_that_session(self):
        text = self._codex_export(target_session="01abc-target", target_session_origin="listed",
                                  target_session_cwd=self.root, handoff_method="manual_paste")
        self.assertIn("已有会话", text)
        self.assertIn("01abc-target", text)
        self.assertNotIn("建议在新会话的首条消息里粘贴本文件路径", text)
        self.assertNotIn("本次**未指定目标会话**", text)

    def test_new_session_footer_does_not_tell_the_reader_to_paste_a_path(self):
        text = self._codex_export(handoff_method="manual_paste")
        footer = text.split("## 目标宿主：Codex")[1]
        self.assertIn("未指定目标会话", footer)
        self.assertIn("新建一个会话", footer)
        self.assertNotIn("粘贴本文件路径", footer)
        self.assertIn("复制正文", footer)
        self.assertIn("上传", footer)

    def test_footer_never_assumes_the_target_can_read_local_paths(self):
        text = self._codex_export(target_session="01abc-target", target_session_origin="listed",
                                  target_session_cwd=self.root, handoff_method="manual_upload")
        self.assertIn("不要假定目标会话能读本机路径", text)
        self.assertIn("手动提供文件", text)

    def test_body_is_re_rendered_not_claimed_to_be_byte_identical(self):
        text = self._codex_export(target_session="01abc-target", target_session_origin="listed",
                                  target_session_cwd=self.root, handoff_method="manual_paste")
        self.assertIn("重新渲染", text)
        self.assertNotIn("正文逐字来自交接文件", text)

    def test_listed_codex_id_is_only_a_note_for_a_non_codex_target(self):
        self._publish()
        result = export.build(self.store, "demo", target="doubao",
                              target_session="01abc-target", target_session_origin="listed",
                              handoff_method="manual_paste")
        self.assertEqual(result["route"]["session_origin"], "manual")
        self.assertIn("手动填写", result["text"])

    def test_bad_handoff_method_is_refused(self):
        self._publish()
        self._raised(export.build, self.store, "demo", handoff_method="auto-send")

    def test_unnamed_method_is_reported_as_a_hint(self):
        self._publish()
        result = export.build(self.store, "demo")
        self.assertTrue(any("未声明交接方式" in item for item in result["route_warnings"]))
        self.assertIn("未指定（仅记录", result["text"])

    def test_route_never_rewrites_current_md(self):
        self._publish(goal=["把交接投递到一个全新的 Codex 会话"])
        before = self._read_bytes(self._current())
        export.build(self.store, "demo", target="codex", target_session="01abc",
                     target_session_origin="listed", handoff_method="manual_paste")
        self.assertEqual(self._read_bytes(self._current()), before)

    def test_form_fingerprint_tracks_target_changes(self):
        self._publish()
        first = export.build(self.store, "demo", target="codex", handoff_method="manual_paste")
        second = export.build(self.store, "demo", target="codex", handoff_method="manual_paste")
        third = export.build(self.store, "demo", target="generic", handoff_method="manual_paste")
        self.assertEqual(first["form_fingerprint"], second["form_fingerprint"])
        self.assertNotEqual(first["form_fingerprint"], third["form_fingerprint"])

    # --- R8-E: optional UTF-8 BOM --------------------------------------
    def test_section_numbers_stay_contiguous_without_a_note(self):
        self._publish()
        text = export.build(self.store, "demo", handoff_method="manual_paste")["text"]
        numbers = [int(line[3:].split(".")[0]) for line in text.splitlines()
                   if line.startswith("## ") and line[3:].split(".")[0].isdigit()]
        self.assertEqual(numbers, list(range(numbers[0], numbers[0] + len(numbers))),
                         "an optional section must not leave a hole in the numbering")

    def test_bom_export_is_opt_in_and_keeps_the_same_text(self):
        self._publish(goal=["中文目标 with English words"])
        plain = export.build(self.store, "demo", handoff_method="manual_paste")
        bom = export.build(self.store, "demo", handoff_method="manual_paste", bom=True)

        self.assertEqual(bom["text"], plain["text"], "BOM must not change the generated text")
        self.assertFalse(bom["text"].startswith("\ufeff"))
        self.assertEqual(bom["encoding"], "utf-8-bom")
        self.assertIn("-bom-", bom["filename"])
        self.assertNotIn("-bom-", plain["filename"])

        plain_path = export.write(plain, self.out)
        bom_path = export.write(bom, self.out)
        self.assertFalse(self._read_bytes(plain_path).startswith(b"\xef\xbb\xbf"))
        raw = self._read_bytes(bom_path)
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(raw.decode("utf-8-sig"), plain["text"])
        self.assertIn("中文目标", raw.decode("utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
