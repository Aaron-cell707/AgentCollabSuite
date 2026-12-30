"""Safety tests: static audit of the shipped runtime, hook contract, no host writes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import audit  # noqa: E402


class StaticAuditTests(unittest.TestCase):
    def test_runtime_has_no_forbidden_capabilities(self):
        findings, reviewed = audit.scan()
        self.assertEqual(findings, [], "static audit findings: %s" % findings)
        self.assertGreater(len(list(audit.iter_files())), 10)

    def test_reviewed_exceptions_are_exactly_the_known_set(self):
        """An exception must be named here before it is accepted anywhere."""
        _findings, reviewed = audit.scan()
        seen = {(entry["file"], entry["check"]) for entry in reviewed}
        self.assertEqual(
            seen,
            {("ahh/install.py", "child_process"),
             ("ahh/sessions.py", "child_process")},
            "new reviewed exception appeared: %s" % seen,
        )
        for entry in reviewed:
            self.assertIn((entry["file"], entry["check"]), audit.ALLOW)

    def test_audit_script_reports_clean(self):
        result = subprocess.run(
            [sys.executable, os.path.join(REPO, "scripts", "audit.py")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("audit: clean", result.stdout)

    def test_no_hardcoded_codex_or_dsh_profile_writes(self):
        for path in audit.iter_files():
            text = open(path, "r", encoding="utf-8", errors="replace").read()
            self.assertNotIn("~/.codex/hooks.json", text)
            self.assertNotIn(".codex\\\\hooks.json", text)
            self.assertNotIn("~/.dsh/profiles", text)


class HookContractTests(unittest.TestCase):
    def setUp(self):
        self.template_path = os.path.join(REPO, "adapters", "codex", "hooks.example.json")
        with open(self.template_path, "r", encoding="utf-8") as handle:
            self.template = json.load(handle)

    def test_template_is_valid_json_with_known_events(self):
        self.assertIn("hooks", self.template)
        known = {
            "SessionStart",
            "SessionEnd",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "PermissionRequest",
            "PreCompact",
            "PostCompact",
            "Stop",
            "SubagentStart",
            "SubagentStop",
            "PostModelRequest",
        }
        for event in self.template["hooks"]:
            self.assertIn(event, known)

    def test_template_does_not_block_stop_or_duplicate_events(self):
        text = json.dumps(self.template)
        self.assertNotIn('"decision"', text)
        self.assertNotIn("block", text)
        events = list(self.template["hooks"])
        self.assertEqual(len(events), len(set(events)), "duplicate hook event registration")

    def test_template_has_no_target_side_default_path(self):
        text = json.dumps(self.template)
        self.assertIn("<AHH_DIR>", text)
        self.assertNotIn("C:\\\\Users", text)

    def test_command_windows_is_powershell_safe(self):
        """Codex runs Windows hook commands through `powershell.exe -NoProfile -Command`.

        A cmd/POSIX style value such as `"C:\\path\\hook.cmd" Arg` is parsed by
        PowerShell as a string expression followed by an unexpected bareword, so
        the hook process exits 1 before the wrapper or the interpreter ever runs
        (observed in R2.1-FIX). The only safe form documented here is the
        PowerShell call operator followed by single-quoted paths.
        """
        handlers = [
            handler
            for groups in self.template["hooks"].values()
            for group in groups
            for handler in group["hooks"]
        ]
        self.assertTrue(handlers, "template declares no hook handlers")
        for handler in handlers:
            value = handler["commandWindows"]
            self.assertTrue(
                value.startswith("& "),
                "commandWindows must start with the PowerShell call operator: %r" % value,
            )
            self.assertNotIn(
                '"',
                value,
                "double quotes around the program are a PowerShell parser error: %r" % value,
            )

    def test_skill_marks_doubao_monitoring_unsupported(self):
        skill = os.path.join(REPO, "skills", "agent-handoff-hub", "SKILL.md")
        text = open(skill, "r", encoding="utf-8").read()
        self.assertIn("UNSUPPORTED", text)
        self.assertIn("CURRENT.md", text)


if __name__ == "__main__":
    unittest.main()
