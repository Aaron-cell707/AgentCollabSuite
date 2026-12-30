"""Tests for the read-only Codex session client (R8-C1).

A local JSON-RPC stand-in is used for the protocol, so these tests never need a
real Codex install, never start a model, and never read a conversation. A
separate live probe (run manually) is what proves the real CLI shape.
"""

import os
import subprocess
import sys
import unittest
from unittest import mock

from ahh import sessions

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_codex_app_server.py")


def fake_command():
    return [sys.executable, FAKE]


class NormalizeTests(unittest.TestCase):
    def test_case_and_separator_are_normalised(self):
        self.assertEqual(sessions.normalize_root(r"E:\Work\项目\ "), r"e:\work\项目")
        self.assertTrue(sessions.same_project(r"E:\Work\项目", r"e:\work\项目\\"))
        self.assertFalse(sessions.same_project(r"E:\A", r"E:\B"))
        self.assertFalse(sessions.same_project("", ""))


class RowTests(unittest.TestCase):
    def test_row_keeps_only_metadata(self):
        row = sessions._row({
            "id": "abc", "sessionId": "abc", "name": "标题", "cwd": r"E:\p",
            "updatedAt": "2026-11-16T00:00:00Z", "status": {"type": "notLoaded"},
            "canAcceptDirectInput": False, "preview": "对话内容不该出现",
        })
        self.assertEqual(row["title"], "标题")
        self.assertEqual(row["status"], "notLoaded")
        self.assertFalse(row["loaded"])
        self.assertNotIn("preview", row)

    def test_filter_drops_other_projects_and_incomplete_rows(self):
        items = [
            {"id": "a", "cwd": r"E:\lab\项目", "status": {"type": "idle"}, "canAcceptDirectInput": True},
            {"id": "b", "cwd": r"E:\lab\另一个项目", "status": {"type": "idle"}},
            {"id": "c", "cwd": r"E:\lab\项目\\", "status": {"type": "notLoaded"}},
            {"id": "", "cwd": r"E:\lab\项目"},
            {"id": "d"},
            "not-a-dict",
        ]
        rows = sessions.filter_rows(items, r"e:\LAB\项目")
        self.assertEqual([row["id"] for row in rows], ["a", "c"])

    def test_sort_uses_updated_at_desc(self):
        rows = [{"id": "old", "updated_at": "2026-01-01"},
                {"id": "new", "updated_at": "2026-11-01"}]
        self.assertEqual([row["id"] for row in sessions.sort_rows(rows)], ["new", "old"])

    def test_not_loaded_is_never_direct_even_if_flag_is_true(self):
        row = sessions._row({"id": "x", "cwd": r"E:\p", "status": {"type": "notLoaded"},
                             "canAcceptDirectInput": True})
        caps = sessions.capabilities(row)
        self.assertFalse(caps["direct"])
        self.assertIn("不能当作可发送", caps["summary"])

    def test_loaded_row_reports_direct_but_stage_says_not_enabled(self):
        row = sessions._row({"id": "x", "cwd": r"E:\p", "status": {"type": "idle"},
                             "canAcceptDirectInput": True})
        caps = sessions.capabilities(row)
        self.assertTrue(caps["direct"])
        self.assertIn("本阶段未启用", caps["summary"])

    def test_empty_selection_is_manual(self):
        caps = sessions.capabilities(None)
        self.assertFalse(caps["readable"])
        self.assertEqual(caps["summary"], sessions.CAP_MANUAL)

    def test_display_value_contains_id_for_lookup(self):
        row = sessions._row({"id": "abc", "cwd": r"E:\p", "name": "标题"})
        self.assertIn("abc", sessions.display_value(row))
        self.assertIn("标题", sessions.describe_row(row))


class ClientTests(unittest.TestCase):
    def test_lists_only_this_project_and_closes_the_child(self):
        result = sessions.load_sessions(r"E:\lab\项目", command=fake_command(), timeout=15)
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["returned"], 3)
        ids = [row["id"] for row in result["rows"]]
        self.assertEqual(len(ids), 2)
        self.assertNotIn("33333333-3333-3333-3333-333333333333", ids)
        self.assertTrue(all(row["cwd"].rstrip("\\").lower() == r"e:\lab\项目" for row in result["rows"]))

    def test_timeout_is_reported_not_retried(self):
        env = dict(os.environ, AHH_FAKE_MODE="timeout")
        # The fake server inherits the mode through the environment; spawn with it.
        old = os.environ.get("AHH_FAKE_MODE")
        os.environ["AHH_FAKE_MODE"] = "timeout"
        try:
            result = sessions.load_sessions(r"E:\lab\项目", command=fake_command(), timeout=1.5)
        finally:
            if old is None:
                os.environ.pop("AHH_FAKE_MODE", None)
            else:
                os.environ["AHH_FAKE_MODE"] = old
        self.assertFalse(result["ok"])
        self.assertIn("没有响应", result["error"])

    def test_bad_response_shape_is_an_error(self):
        old = os.environ.get("AHH_FAKE_MODE")
        os.environ["AHH_FAKE_MODE"] = "bad"
        try:
            result = sessions.load_sessions(r"E:\lab\项目", command=fake_command(), timeout=10)
        finally:
            if old is None:
                os.environ.pop("AHH_FAKE_MODE", None)
            else:
                os.environ["AHH_FAKE_MODE"] = old
        self.assertFalse(result["ok"])
        self.assertIn("格式异常", result["error"])

    def test_missing_cli_degrades_with_a_readable_message(self):
        result = sessions.load_sessions(r"E:\lab\项目", exe="", timeout=5)
        self.assertFalse(result["ok"])
        self.assertIn("找不到 Codex CLI", result["error"])

    def test_context_manager_terminates_child(self):
        client = sessions.CodexSessions(command=fake_command(), timeout=10)
        with client:
            listing = client.list_threads(r"E:\lab\项目")
            self.assertEqual(len(listing["rows"]), 2)
            proc = client._proc
        self.assertIsNotNone(proc.poll())
        self.assertIsNone(client._proc)

    def test_real_cli_is_located_without_hardcoding(self):
        exe = sessions.find_codex_exe()
        if not exe:
            self.skipTest("no Codex CLI on this machine")
        self.assertTrue(os.path.isfile(exe))
        self.assertIn("codex", os.path.basename(exe).lower())


class SpawnFlagTests(unittest.TestCase):
    """A GUI process has no console, so Windows opens one for every console
    child. Only the GUI path may ask for CREATE_NO_WINDOW; stdio is unchanged.
    """

    def spawn(self, **kwargs):
        proc = mock.MagicMock()
        proc.stdin = mock.MagicMock()
        thread = mock.MagicMock()
        with mock.patch("ahh.sessions.subprocess.Popen", return_value=proc) as popen, \
                mock.patch("ahh.sessions.threading.Thread", return_value=thread), \
                mock.patch.object(sessions.CodexSessions, "_request", return_value={}), \
                mock.patch.object(sessions.CodexSessions, "_notify", return_value=None):
            client = sessions.CodexSessions(command=[sys.executable, FAKE], timeout=5,
                                            **kwargs)
            client.start()
            client.close()
        return popen

    def test_gui_path_suppresses_the_console_window(self):
        if os.name != "nt":
            self.skipTest("CREATE_NO_WINDOW only exists on Windows")
        popen = self.spawn(no_window=True)
        self.assertEqual(popen.call_args.kwargs.get("creationflags"),
                         subprocess.CREATE_NO_WINDOW)

    def test_default_path_keeps_the_console(self):
        popen = self.spawn()
        self.assertNotIn("creationflags", popen.call_args.kwargs)

    def test_posix_ignores_no_window(self):
        with mock.patch.object(sessions.os, "name", "posix"):
            popen = self.spawn(no_window=True)
        self.assertNotIn("creationflags", popen.call_args.kwargs)

    def test_stdio_contract_is_unchanged(self):
        popen = self.spawn(no_window=True)
        kwargs = popen.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.PIPE)
        self.assertIs(kwargs["stdout"], subprocess.PIPE)
        self.assertIs(kwargs["stderr"], subprocess.PIPE)
        self.assertTrue(kwargs["text"])
        self.assertEqual(kwargs["encoding"], "utf-8")
        self.assertEqual(kwargs["bufsize"], 1)
        self.assertEqual(popen.call_args.args[0], [sys.executable, FAKE])

    def test_only_the_gui_wires_no_window_in(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "ahh", "ui", "app.py")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("sessions.load_sessions(project, no_window=True)", text)
        self.assertIn("delivery.DeliveryClient(timeout=45.0, no_window=True)", text)


if __name__ == "__main__":
    unittest.main()
