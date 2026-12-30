"""Tests for the cross-project launcher and the Skill's documented commands.

The launcher is the only entry point an agent in another project is expected to
use, so these tests pin three things: a project root is always explicit, the
AHH checkout can never be the target project, and every command written in
``skills/agent-handoff-hub/SKILL.md`` is a command the CLI actually accepts.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ahh_launcher  # noqa: E402
from ahh import cli  # noqa: E402

SKILL = os.path.join(ROOT, "skills", "agent-handoff-hub", "SKILL.md")
LAUNCHER_REF = "E:\\AI\\AgentHandoffHub\\ahh.cmd"


def run_launcher(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ahh_launcher.main(argv)
    return code, out.getvalue(), err.getvalue()


class LauncherContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh launcher \u6d4b\u8bd5 ")
        self.project = os.path.join(self.tmp, "proj")
        os.makedirs(self.project)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_project_root_is_required(self):
        code, _, err = run_launcher([])
        self.assertEqual(code, 2)
        self.assertIn("usage:", err)

    def test_help_is_success(self):
        code, out, _ = run_launcher(["--help"])
        self.assertEqual(code, 0)
        self.assertIn("ahh.cmd <project-root>", out)

    def test_ahh_checkout_is_refused_as_project(self):
        code, _, err = run_launcher([ROOT, "tasks"])
        self.assertEqual(code, 2)
        self.assertIn("refusing to use the AHH checkout", err)

    def test_missing_project_directory_is_refused(self):
        code, _, err = run_launcher([os.path.join(self.tmp, "nope"), "tasks"])
        self.assertEqual(code, 2)
        self.assertIn("not a directory", err)

    def test_root_must_not_be_passed_twice(self):
        code, _, err = run_launcher([self.project, "tasks", "--root", "x"])
        self.assertEqual(code, 2)
        self.assertIn("do not pass --root", err)

    def test_command_is_required(self):
        code, _, err = run_launcher([self.project])
        self.assertEqual(code, 2)
        self.assertIn("missing <command>", err)

    def test_project_root_is_injected_before_the_subcommand(self):
        real = os.path.realpath(self.project)
        with mock.patch("ahh.cli.main", return_value=0) as entry:
            code, _, _ = run_launcher([self.project, "resume", "--task", "t1"])
        self.assertEqual(code, 0)
        self.assertEqual(entry.call_args[0][0], ["--root", real, "resume", "--task", "t1"])

    def test_unknown_ahh_home_is_reported(self):
        with mock.patch.dict(os.environ, {"AHH_HOME": os.path.join(self.tmp, "gone")}):
            code, _, err = run_launcher([self.project, "tasks"])
        self.assertEqual(code, 2)
        self.assertIn("AHH_HOME does not exist", err)

    def test_help_flag_after_project_still_reaches_the_cli(self):
        real = os.path.realpath(self.project)
        with mock.patch("ahh.cli.main", return_value=0) as entry:
            run_launcher([self.project, "--help"])
        self.assertEqual(entry.call_args[0][0][:2], ["--root", real])


class CrossProjectIsolationTests(unittest.TestCase):
    """End-to-end through the real CLI, from a working directory that is neither
    the AHH checkout nor the target project."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahh iso \u9694\u79bb ")
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp)

    def tearDown(self):
        os.chdir(self.old_cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _project(self, name, marker):
        project = os.path.join(self.tmp, name)
        os.makedirs(project)
        with open(os.path.join(project, "note.txt"), "w", encoding="utf-8") as handle:
            handle.write(marker + "\n")
        return project

    def _draft(self, project, marker):
        path = os.path.join(self.tmp, "draft-%s.json" % os.path.basename(project).replace(" ", "_"))
        draft = {
            "task_id": "same-task",
            "title": marker,
            "status": "UNVERIFIED",
            "goal": ["isolate " + marker],
            "acceptance": ["only this project's handoff is read"],
            "constraints": ["write only inside this project"],
            "verified": [{"fact": marker + " is on disk", "evidence": ["E1"]}],
            "evidence": [{"id": "E1", "kind": "file", "ref": "note.txt", "result": "present"}],
            "inferred": [],
            "decisions": [],
            "changed_files": ["note.txt"],
            "tests": [],
            "pending": [],
            "blockers": [],
            "next_steps": ["run verify"],
            "reverify": ["note.txt hash"],
            "unverified": [],
        }
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(draft, handle, ensure_ascii=False)
        return path

    def test_read_only_commands_do_not_create_state(self):
        project = self._project("empty", "nothing")
        for command in (["tasks"], ["resume", "--task", "same-task"], ["verify", "--task", "same-task"]):
            code, _, _ = run_launcher([project] + command)
            self.assertIn(code, (0, 1))
        self.assertFalse(os.path.isdir(os.path.join(project, ".handoff")))

    def test_two_projects_with_the_same_task_id_stay_separate(self):
        left = self._project("left", "LEFT-ONLY")
        right = self._project("right", "RIGHT-ONLY")
        for project, marker in ((left, "LEFT-ONLY"), (right, "RIGHT-ONLY")):
            self.assertEqual(run_launcher([project, "init"])[0], 0)
            code, _, err = run_launcher([project, "save", "--task", "same-task",
                                         "--input", self._draft(project, marker)])
            self.assertEqual(code, 0, err)

        code, out, _ = run_launcher([left, "resume", "--task", "same-task"])
        self.assertEqual(code, 0)
        self.assertIn("LEFT-ONLY", out)
        self.assertNotIn("RIGHT-ONLY", out)

        code, out, _ = run_launcher([right, "resume", "--task", "same-task"])
        self.assertEqual(code, 0)
        self.assertIn("RIGHT-ONLY", out)
        self.assertNotIn("LEFT-ONLY", out)

    def test_changed_file_hash_is_reported_as_a_failure(self):
        project = self._project("hash", "stable")
        self.assertEqual(run_launcher([project, "init"])[0], 0)
        self.assertEqual(run_launcher([project, "save", "--task", "same-task",
                                       "--input", self._draft(project, "hash")])[0], 0)
        self.assertEqual(run_launcher([project, "verify", "--task", "same-task"])[0], 0)

        with open(os.path.join(project, "note.txt"), "a", encoding="utf-8") as handle:
            handle.write("changed\n")
        code, out, _ = run_launcher([project, "verify", "--task", "same-task"])
        self.assertEqual(code, 1)
        self.assertIn("changed since the handoff", out)
        self.assertIn("NOT VERIFIED", out)

        code, out, _ = run_launcher([project, "resume", "--task", "same-task"])
        self.assertIn("FAILED file: note.txt", out)
        # R7-C1.5: a brief whose independent checks failed is a failed restore.
        self.assertEqual(code, 1)

    def test_missing_meta_is_reported_not_guessed(self):
        project = self._project("broken", "x")
        self.assertEqual(run_launcher([project, "init"])[0], 0)
        self.assertEqual(run_launcher([project, "save", "--task", "same-task",
                                       "--input", self._draft(project, "broken")])[0], 0)
        current = os.path.join(project, ".handoff", "same-task", "CURRENT.md")
        with open(current, "r", encoding="utf-8") as handle:
            text = handle.read()
        start = text.index("```ahh-meta")
        end = text.index("```", start + len("```ahh-meta")) + 3
        with open(current, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text[:start] + text[end:])
        code, out, _ = run_launcher([project, "verify", "--task", "same-task"])
        self.assertEqual(code, 1)
        self.assertIn("missing meta field: protocol", out)


class SkillCommandTests(unittest.TestCase):
    """Every command the Skill tells an agent to run must be executable."""

    def _fenced_lines(self):
        with open(SKILL, "r", encoding="utf-8") as handle:
            text = handle.read()
        lines, fenced = [], False
        for line in text.splitlines():
            if line.strip().startswith("```"):
                fenced = not fenced
                continue
            if fenced and line.strip():
                lines.append(line.strip())
        return lines

    def test_skill_has_no_unusable_command_prefix(self):
        for line in self._fenced_lines():
            self.assertFalse(line.startswith("python -m ahh"),
                             "Skill tells the agent to run %r, which fails outside the AHH checkout" % line)

    def test_every_skill_command_parses(self):
        parser = cli.build_parser()
        checked = 0
        for line in self._fenced_lines():
            self.assertTrue(line.startswith(LAUNCHER_REF),
                            "Skill command does not use the launcher: %r" % line)
            tokens = self._split_command(line)
            self.assertEqual(tokens[0], LAUNCHER_REF)
            project, rest = tokens[1], tokens[2:]
            self.assertTrue(project.startswith("<") or re.match(r"^[A-Za-z]:\\", project),
                            "project root must be explicit in %r" % line)
            # argparse must accept the same tokens with the launcher's --root in front.
            parser.parse_args(["--root", os.path.dirname(os.path.abspath(__file__))] + rest)
            checked += 1
        self.assertGreaterEqual(checked, 5, "Skill documentation lost its command examples")

    @staticmethod
    def _split_command(line):
        """Split ``ahh.cmd "<项目根>" verb --flag value`` without shlex eating
        Windows backslashes."""
        body = line[len(LAUNCHER_REF):].strip()
        if body.startswith('"'):
            end = body.index('"', 1)
            project = body[1:end]
            rest = body[end + 1:].split()
        else:
            first, _, tail = body.partition(" ")
            project, rest = first, tail.split()
        return [LAUNCHER_REF, project] + rest


if __name__ == "__main__":
    unittest.main()
