"""R8-B1: the handoff-writing instruction (``ahh brief``).

The brief is the answer to "AHH cannot summarize, so tell the agent that can". These
tests pin what it must contain (project, task, the real CLI flags, the real field
names), what it must never contain (a second protocol, an invented field, a paid
model call), and that it writes nothing.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest

from ahh import brief
from ahh.store import PathSafetyError


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh brief 测试 ")
        self.root = os.path.join(self.tmp, "项目 带 空格")
        os.makedirs(self.root)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _build(self, **kwargs):
        return brief.build_brief(self.root, "task-1", **kwargs)

    def test_project_and_task_appear_verbatim(self):
        result = self._build()
        self.assertIn(self.root, result["text"])
        self.assertIn("任务 ID：task-1", result["text"])
        self.assertEqual(result["project_root"], self.root)

    def test_uses_the_launcher_not_a_bare_module_call(self):
        result = self._build()
        self.assertIn("ahh.cmd", result["text"])
        self.assertNotIn("python -m ahh", result["text"])

    def test_commands_match_the_real_parser_contract(self):
        result = self._build(source_agent="codex", session="sess-abcdef123456")
        text = result["text"]
        # R8-P1: the draft path is absolute and inside .handoff. A bare
        # ``draft.json`` cannot satisfy both "write a draft" and "never write
        # outside .handoff", because the shell's cwd is not the project root.
        self.assertIn(" save --task task-1 --input \"%s\" --generated-by codex" % result["draft_path"],
                      text)
        self.assertTrue(result["draft_path"].startswith(
            os.path.join(self.root, ".handoff", ".state", "drafts")))
        self.assertNotIn("--input draft.json", text)
        self.assertIn("--session sess-abcdef123456", text)
        self.assertIn("verify --task task-1 --json", text)
        self.assertIn("--dry-run", text)
        self.assertIn("show --task task-1", text)

    def test_draft_path_is_unique_and_legal(self):
        result = self._build()
        draft = result["draft_path"]
        self.assertTrue(os.path.isabs(draft))
        self.assertEqual(os.path.normcase(os.path.dirname(draft)),
                         os.path.normcase(os.path.join(self.root, ".handoff", ".state", "drafts")))
        self.assertIn("不要写相对的 `draft.json`", result["text"])

    def test_no_session_still_produces_usable_instruction(self):
        result = self._build(source_agent="codex")
        self.assertIsNone(result["session"])
        self.assertIn("来源会话：未提供", result["text"])
        self.assertNotIn("--session", result["text"])
        self.assertTrue(result["text"].strip())

    def test_failed_attempts_use_blockers_and_do_not_invent_a_field(self):
        text = self._build()["text"]
        self.assertIn("[失败尝试]", text)
        self.assertIn("`blockers`", text)
        # The one thing an eager implementation would add; ahh/1 has no such section.
        self.assertIn("没有失败尝试段", text)

    def test_skeleton_is_valid_json_and_uses_only_real_fields(self):
        text = self._build()["text"]
        start = text.index("```json")
        end = text.index("```", start + 7)
        payload = json.loads(text[start + 7:end])
        self.assertEqual(payload["task_id"], "task-1")
        unknown = set(payload) - set(brief.DRAFT_FIELDS)
        self.assertFalse(unknown, "brief promised fields the parser would drop: %s" % unknown)
        self.assertEqual(payload["status"], "UNVERIFIED")

    def test_unknown_source_agent_is_a_warning_not_an_error(self):
        result = self._build(source_agent="some-new-agent")
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("不在已知取值", result["warnings"][0])

    def test_short_session_id_is_flagged_as_probably_not_a_host_id(self):
        result = self._build(session="abc")
        self.assertTrue(any("很短" in item for item in result["warnings"]))

    def test_purpose_target_and_extra_are_carried_through(self):
        result = self._build(
            purpose="换会话继续",
            target_agent="doubao",
            extra="必须写明 X 仍未验证\n不要再尝试 Y",
        )
        self.assertIn("换会话继续", result["text"])
        self.assertIn("目标 Agent：doubao", result["text"])
        self.assertIn("> 必须写明 X 仍未验证", result["text"])

    def test_missing_project_directory_warns_but_still_builds(self):
        missing = os.path.join(self.tmp, "not-created")
        result = brief.build_brief(missing, "task-1")
        self.assertTrue(any("不存在" in item for item in result["warnings"]))

    def test_bad_task_id_is_refused(self):
        with self.assertRaises(PathSafetyError):
            brief.build_brief(self.root, "../escape")

    def test_brief_writes_nothing(self):
        self._build()
        self.assertFalse(os.path.isdir(os.path.join(self.root, ".handoff")))

    def test_text_states_the_limits(self):
        text = self._build()["text"]
        self.assertIn("不读取、也不总结你的对话", text)
        self.assertIn("不构成身份认证", text)
        self.assertIn("不在这一步启动下一位 Agent", text)

    # --- R8-P1 fixes -------------------------------------------------------
    def _section_prefixes(self, text: str) -> list[str]:
        import re

        found = re.findall(r"^([一二三四五六七八九十]+)、", text, flags=re.M)
        return found

    def test_section_numbers_are_continuous_without_extra(self):
        # The old text went 七 → 九 whenever the optional section was missing.
        text = self._build()["text"]
        prefixes = self._section_prefixes(text)
        self.assertTrue(prefixes)
        self.assertEqual(prefixes, list(brief._CN_NUMBERS[:len(prefixes)]))

    def test_section_numbers_stay_continuous_with_extra(self):
        text = self._build(extra="补充一条要求")["text"]
        prefixes = self._section_prefixes(text)
        self.assertEqual(prefixes, list(brief._CN_NUMBERS[:len(prefixes)]))

    def test_verify_failures_are_classified_not_lumped_into_blockers(self):
        text = self._build()["text"]
        for marker in ("草稿格式错误", "证据或路径无效", "当前交接文件完整性失败", "其他外部依赖"):
            self.assertIn(marker, text, marker)
        self.assertIn("停下来", text)
        self.assertIn("只有第 1、2 类允许在修好之后重新 `save`；第 3 类必须由人介入", text)
        self.assertIn("`save` 会拒绝覆盖", text)
        # The old blanket instruction that this fix removes.
        self.assertNotIn("把失败项原样写回草稿的 blockers，重新 save", text)

    def test_lite_version_is_shorter_but_keeps_every_safety_constraint(self):
        full = self._build()["text"]
        lite = self._build(length="lite")["text"]
        self.assertLess(len(lite), len(full))
        self.assertIn("精简版", lite)
        for required in ("acceptance", "evidence", "constraints", "pending", "next_steps",
                         "reverify", "save --task task-1", "verify --task task-1", "禁止",
                         "完整性失败", "不写 `<项目根>/.handoff` 以外的任何路径"):
            self.assertIn(required, lite, required)

    def test_lite_skeleton_is_valid_json_with_real_fields(self):
        text = self._build(length="lite")["text"]
        start = text.index("```json")
        end = text.index("```", start + 7)
        payload = json.loads(text[start + 7:end])
        self.assertEqual(payload["task_id"], "task-1")
        self.assertFalse(set(payload) - set(brief.DRAFT_FIELDS))

    def test_unknown_length_falls_back_to_full(self):
        result = self._build(length="nonsense")
        self.assertEqual(result["length"], "full")


if __name__ == "__main__":
    unittest.main()
