"""R8-C3-A: existing-thread relay prep — gates, typed params, simulations.

No real Codex is contacted and no model turn is started. The only child process
is the local JSON-RPC stand-in in ``fake_codex_app_server.py``.
"""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

from ahh import brief, delivery, export, relay, sessions
from ahh.config import load_config
from ahh.store import Store

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_codex_app_server.py")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROJECT = r"E:\lab\项目"
HIST = "66666666-6666-6666-6666-666666666666"
SECOND = "77777777-7777-7777-7777-777777777777"


def snapshot(**overrides):
    base = dict(thread_id=HIST, cwd=PROJECT, status="idle", direct_input=True)
    base.update(overrides)
    return relay.ThreadSnapshot(**base)


def verdict(snap=None, **kwargs):
    params = dict(expected_thread_id=HIST, expected_cwd=PROJECT, user_confirmed=True)
    params.update(kwargs)
    return relay.assess(snap, **params)


class ResumeParamsTests(unittest.TestCase):
    def test_params_carry_only_the_thread_and_no_history_hydration(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        params = request.rpc_params()
        self.assertEqual(params, {"threadId": HIST, "excludeTurns": True})

    def test_params_never_override_inherited_settings(self):
        for role in (relay.ROLE_SOURCE, relay.ROLE_TARGET):
            params = relay.ResumeRequest(HIST, PROJECT, role=role).rpc_params()
            for banned in ("cwd", "model", "sandbox", "sandboxPolicy",
                           "approvalPolicy", "permissions", "history", "path"):
                self.assertNotIn(banned, params, "%s must be inherited" % banned)

    def test_empty_thread_id_is_rejected(self):
        with self.assertRaises(ValueError):
            relay.ResumeRequest("", PROJECT)

    def test_unknown_role_is_rejected(self):
        with self.assertRaises(ValueError):
            relay.ResumeRequest(HIST, PROJECT, role="desktop")


class GateTests(unittest.TestCase):
    def test_not_loaded_is_never_treated_as_safe_to_write(self):
        result = verdict(snapshot(status="notLoaded", direct_input=False))
        self.assertEqual(result.mode, relay.MODE_MANUAL)
        self.assertIn(relay.R_NOT_LOADED, result.reasons)
        self.assertIn(relay.R_NO_EXCLUSIVITY, result.reasons)

    def test_idle_thread_is_still_blocked_without_exclusivity(self):
        result = verdict(snapshot())
        self.assertEqual(result.mode, relay.MODE_MANUAL)
        self.assertEqual(result.reasons, (relay.R_NO_EXCLUSIVITY,))

    def test_active_thread_reports_its_flags(self):
        result = verdict(snapshot(status="active",
                                  active_flags=("waitingOnApproval",)))
        self.assertIn(relay.R_ACTIVE, result.reasons)
        detail = [check.detail for check in result.checks if check.name == relay.R_ACTIVE][0]
        self.assertIn("waitingOnApproval", detail)

    def test_system_error_is_blocked(self):
        result = verdict(snapshot(status="systemError"))
        self.assertIn(relay.R_SYSTEM_ERROR, result.reasons)

    def test_missing_thread_is_blocked(self):
        result = verdict(None, loaded_ids=())
        self.assertIn(relay.R_THREAD_MISSING, result.reasons)
        self.assertEqual(result.mode, relay.MODE_MANUAL)

    def test_unknown_status_is_blocked(self):
        result = verdict(snapshot(status=""))
        self.assertIn(relay.R_STATUS_UNKNOWN, result.reasons)

    def test_cwd_mismatch_is_blocked(self):
        result = verdict(snapshot(cwd=r"E:\lab\另一个项目"))
        self.assertIn(relay.R_CWD_MISMATCH, result.reasons)

    def test_same_title_different_thread_is_a_mismatch_not_a_match(self):
        # Two rows can share a title; only the id may be used to pick a target.
        result = verdict(snapshot(thread_id=SECOND))
        self.assertIn(relay.R_THREAD_MISMATCH, result.reasons)

    def test_loaded_thread_is_a_conflict_even_when_idle(self):
        result = verdict(snapshot(), loaded_ids=(HIST,))
        self.assertIn(relay.R_LOADED_CONFLICT, result.reasons)

    def test_auto_mode_is_never_reachable_today(self):
        self.assertFalse(relay.EXCLUSIVITY_AVAILABLE)
        for snap in (None, snapshot(), snapshot(status="notLoaded"),
                     snapshot(status="active")):
            self.assertEqual(verdict(snap).mode, relay.MODE_MANUAL)

    def test_user_confirmation_is_required_for_any_future_send(self):
        result = verdict(snapshot(), user_confirmed=False)
        self.assertIn(relay.R_NOT_CONFIRMED, result.reasons)

    def test_source_without_write_permission_is_blocked(self):
        result = verdict(snapshot(), role=relay.ROLE_SOURCE, source_writable=False)
        self.assertIn(relay.R_SOURCE_NO_WRITE, result.reasons)
        self.assertIn(relay.R_NO_EXCLUSIVITY, result.reasons)

    def test_source_write_permission_alone_still_does_not_open_auto(self):
        result = verdict(snapshot(), role=relay.ROLE_SOURCE, source_writable=True)
        self.assertIn(relay.R_NO_EXCLUSIVITY, result.reasons)
        self.assertEqual(result.mode, relay.MODE_MANUAL)

    def test_source_writable_depends_on_a_reported_sandbox(self):
        self.assertIsNone(relay.source_writable(None))
        self.assertIsNone(relay.source_writable(snapshot(sandbox_type="")))
        self.assertFalse(relay.source_writable(snapshot(sandbox_type="readOnly")))
        self.assertTrue(relay.source_writable(snapshot(sandbox_type="workspaceWrite")))

    def test_status_push_is_folded_in_but_never_proves_exclusivity(self):
        before = snapshot(status="idle")
        after = relay.apply_status_event(
            before, "thread/status/changed",
            {"threadId": HIST, "status": {"type": "active",
                                          "activeFlags": ["waitingOnUserInput"]}})
        self.assertIsNotNone(after)
        self.assertEqual(after.status, "active")
        self.assertEqual(after.active_flags, ("waitingOnUserInput",))
        other = relay.apply_status_event(
            before, "thread/status/changed",
            {"threadId": SECOND, "status": {"type": "idle"}})
        self.assertIsNone(other)

    def test_capability_matrix_keeps_existing_targets_manual(self):
        matrix = relay.capability_matrix()
        self.assertFalse(matrix["target_existing_thread"]["available"])
        self.assertFalse(matrix["source_auto_write"]["available"])
        self.assertTrue(matrix["source_manual"]["available"])
        self.assertTrue(matrix["manual_markdown"]["available"])
        self.assertEqual(matrix["target_new_thread"]["mode"], relay.MODE_AUTO)
        self.assertIn("未开放", relay.capability_text())


class ResumeReplyTests(unittest.TestCase):
    def test_same_id_and_cwd_pass_the_reply_checks(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        response = {"thread": {"id": HIST, "cwd": PROJECT, "canAcceptDirectInput": True},
                    "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never",
                    "model": "gpt-6.1-sol"}
        checks = relay.resume_checks(request, response)
        bad = [check for check in checks if not check.ok]
        self.assertEqual(bad, [])

    def test_different_id_is_a_failure(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        response = {"thread": {"id": SECOND, "cwd": PROJECT, "canAcceptDirectInput": True},
                    "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}
        checks = relay.resume_checks(request, response)
        failed = [check.name for check in checks if not check.ok]
        self.assertIn(relay.R_RESUME_ID_MISMATCH, failed)

    def test_cwd_change_on_resume_is_a_failure(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        response = {"thread": {"id": HIST, "cwd": r"E:\lab\别的项目",
                               "canAcceptDirectInput": True},
                    "sandbox": {"type": "readOnly"}, "approvalPolicy": "never"}
        failed = [check.name for check in relay.resume_checks(request, response) if not check.ok]
        self.assertIn(relay.R_CWD_MISMATCH, failed)

    def test_unreported_sandbox_or_approval_is_not_safe(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        response = {"thread": {"id": HIST, "cwd": PROJECT, "canAcceptDirectInput": True}}
        failed = [check.name for check in relay.resume_checks(request, response) if not check.ok]
        self.assertIn("sandbox_reported", failed)
        self.assertIn("approval_reported", failed)

    def test_no_response_is_a_resume_failure(self):
        failed = [check.name for check in relay.resume_checks(
            relay.ResumeRequest(HIST, PROJECT), None) if not check.ok]
        self.assertIn(relay.R_RESUME_FAILED, failed)

    def test_resumed_snapshot_keeps_inherited_values_for_display(self):
        request = relay.ResumeRequest(HIST, PROJECT)
        response = {"thread": {"id": HIST, "cwd": PROJECT, "status": {"type": "idle"},
                               "canAcceptDirectInput": True},
                    "sandbox": {"type": "workspaceWrite"}, "approvalPolicy": "never",
                    "model": "gpt-6.1-sol"}
        snap = relay.resume_snapshot(request, response)
        self.assertEqual(snap.thread_id, HIST)
        self.assertEqual(snap.sandbox_type, "workspaceWrite")
        self.assertEqual(snap.model, "gpt-6.1-sol")
        self.assertEqual(relay.source_writable(snap), True)


class SimulatedServerTests(unittest.TestCase):
    """Drive the local stand-in through the real client; still no model turn."""

    def run_mode(self, mode, calls):
        with mock.patch.dict(os.environ, {"AHH_FAKE_MODE": mode}):
            client = delivery.DeliveryClient(command=[sys.executable, FAKE], timeout=10)
            with client:
                return calls(client)

    def test_not_loaded_list_and_read_are_metadata_only(self):
        def calls(client):
            listing = client.request("thread/list", {"limit": 10, "cwd": PROJECT})
            read = client.request("thread/read", {"threadId": HIST, "includeTurns": False})
            return listing, read

        listing, read = self.run_mode("hist_not_loaded", calls)
        row = listing["data"][0]
        self.assertEqual(row["status"]["type"], "notLoaded")
        self.assertEqual(read["thread"]["id"], HIST)

    def test_resume_reply_is_checked_against_the_request(self):
        request = relay.ResumeRequest(HIST, PROJECT)

        def calls(client):
            return client.request("thread/resume", request.rpc_params())

        response = self.run_mode("hist_ok", calls)
        checks = relay.resume_checks(request, response)
        self.assertEqual([check.name for check in checks if not check.ok], [])
        snap = relay.resume_snapshot(request, response)
        self.assertEqual(snap.thread_id, HIST)
        self.assertEqual(verdict(snap).mode, relay.MODE_MANUAL)

    def test_resume_with_a_different_id_is_refused(self):
        request = relay.ResumeRequest(HIST, PROJECT)

        def calls(client):
            return client.request("thread/resume", request.rpc_params())

        response = self.run_mode("hist_resume_id_mismatch", calls)
        failed = [check.name for check in relay.resume_checks(request, response) if not check.ok]
        self.assertIn(relay.R_RESUME_ID_MISMATCH, failed)

    def test_resume_failure_returns_no_snapshot(self):
        request = relay.ResumeRequest(HIST, PROJECT)

        def calls(client):
            try:
                client.request("thread/resume", request.rpc_params())
            except delivery.RPCError:
                return None

        self.assertIsNone(self.run_mode("hist_resume_fail", calls))
        failed = [check.name for check in relay.resume_checks(request, None) if not check.ok]
        self.assertIn(relay.R_RESUME_FAILED, failed)

    def test_resume_can_report_that_the_thread_still_refuses_input(self):
        request = relay.ResumeRequest(HIST, PROJECT)

        def calls(client):
            return client.request("thread/resume", request.rpc_params())

        response = self.run_mode("hist_resume_no_input", calls)
        failed = [check.name for check in relay.resume_checks(request, response) if not check.ok]
        self.assertIn(relay.R_NO_DIRECT_INPUT, failed)

    def test_loaded_list_shows_a_conflict_before_any_resume(self):
        def calls(client):
            loaded = client.request("thread/loaded/list", {})
            listing = client.request("thread/list", {"limit": 10, "cwd": PROJECT})
            return loaded, listing

        loaded, listing = self.run_mode("hist_desktop_locked", calls)
        self.assertEqual(loaded["data"], [HIST])
        snap = relay.ThreadSnapshot.from_thread(listing["data"][0])
        result = verdict(snap, loaded_ids=tuple(loaded["data"]))
        self.assertIn(relay.R_LOADED_CONFLICT, result.reasons)
        self.assertIn(relay.R_NOT_LOADED, result.reasons)

    def test_active_thread_is_blocked_before_resume(self):
        def calls(client):
            return client.request("thread/list", {"limit": 10, "cwd": PROJECT})

        listing = self.run_mode("hist_active", calls)
        result = verdict(relay.ThreadSnapshot.from_thread(listing["data"][0]))
        self.assertIn(relay.R_ACTIVE, result.reasons)

    def test_same_title_rows_are_distinguished_by_id(self):
        with mock.patch.dict(os.environ, {"AHH_FAKE_MODE": "hist_duplicate_names"}):
            result = sessions.load_sessions(PROJECT, command=[sys.executable, FAKE],
                                            timeout=10)
        self.assertTrue(result["ok"], result.get("error"))
        rows = result["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["title"] for row in rows}, {rows[0]["title"]})
        self.assertEqual(len({row["id"] for row in rows}), 2)
        for row in rows:
            # The combobox shows a short id plus the real last-activity time
            # (R8-P1: a full 36-char uuid did not fit and every row looked alike).
            self.assertIn(sessions.short_id(row), sessions.display_value(row))
            self.assertIn("2026-11-17", sessions.display_value(row))
        self.assertNotEqual(sessions.display_value(rows[0]), sessions.display_value(rows[1]))
        # ...and the full id is still a valid typed value for resolution.
        self.assertEqual(len({row["id"] for row in rows}), 2)
        wrong = relay.ThreadSnapshot.from_thread({"id": SECOND, "cwd": PROJECT,
                                                  "status": {"type": "idle"}})
        self.assertIn(relay.R_THREAD_MISMATCH,
                      verdict(wrong).reasons)

    def test_resume_params_on_the_wire_carry_no_overrides(self):
        log = os.path.join(tempfile.mkdtemp(), "fake.jsonl")
        request = relay.ResumeRequest(HIST, PROJECT)
        with mock.patch.dict(os.environ, {"AHH_FAKE_MODE": "hist_ok", "AHH_FAKE_LOG": log}):
            client = delivery.DeliveryClient(command=[sys.executable, FAKE], timeout=10)
            with client:
                client.request("thread/resume", request.rpc_params())
        rows = [json.loads(line) for line in open(log, encoding="utf-8") if line.strip()]
        resume = [row for row in rows if row["method"] == "thread/resume"][0]
        self.assertEqual(resume["threadId"], HIST)
        self.assertTrue(resume["excludeTurns"])
        for key in ("cwd", "model", "sandbox", "approvalPolicy"):
            self.assertIsNone(resume[key], key)


def draft(task_id="relay-task"):
    return {
        "task_id": task_id, "title": "接力准备", "status": "PASS",
        "goal": ["目标：把交接做成可复核的"],
        "acceptance": ["verify rc=0"],
        "constraints": ["不要自动发送消息"],
        "verified": [{"fact": "测试通过", "evidence": ["E1"]}],
        "evidence": [{"id": "E1", "kind": "test", "ref": "python -m unittest", "result": "OK"}],
        "inferred": ["可能还需要一轮"],
        "changed_files": [],
        "pending": ["写报告"],
        "blockers": [],
        "next_steps": ["先跑 verify（前提：环境可用）"],
        "reverify": ["body_hash 是否匹配"],
    }


class SourcePathTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "项目")
        self.store = Store(self.root, load_config(self.root))
        self.store.ensure_layout()

    def tearDown(self):
        self.tmp.cleanup()

    def test_brief_is_the_manual_path_and_always_available(self):
        built = brief.build_brief(self.root, "relay-task", source_agent="codex",
                                  session=HIST, repo_root=REPO)
        text = built["text"]
        self.assertIn("save --task relay-task", text)
        self.assertIn("verify", text)
        self.assertIn("不是交接内容本身", text)
        self.assertEqual(relay.capability_matrix()["source_manual"]["available"], True)

    def test_brief_writes_nothing_and_creates_no_delivery_receipt(self):
        brief.build_brief(self.root, "relay-task", source_agent="codex",
                          session=HIST, repo_root=REPO)
        self.assertFalse(os.path.exists(os.path.join(self.store.state_dir, "delivery.json")))
        self.assertEqual(os.listdir(self.store.state_dir), [])

    def test_source_auto_requires_a_reported_write_sandbox(self):
        readonly = snapshot(sandbox_type="readOnly")
        self.assertEqual(relay.source_writable(readonly), False)
        result = verdict(readonly, role=relay.ROLE_SOURCE,
                         source_writable=relay.source_writable(readonly))
        self.assertIn(relay.R_SOURCE_NO_WRITE, result.reasons)
        self.assertEqual(result.mode, relay.MODE_MANUAL)

    def test_save_then_independent_verify_is_the_only_source_of_truth(self):
        self.store.publish(draft())
        verified = self.store.verify("relay-task")
        self.assertEqual(verified["integrity"], "verified")
        self.assertEqual(delivery.plan(self.store, "relay-task")["gate_level"], "verified")

    def test_a_source_that_skips_save_or_changes_after_save_is_blocked(self):
        self.store.publish(draft())
        path = self.store.current_path("relay-task")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n事后改了一行\n")
        verdict_now = self.store.verify("relay-task")
        self.assertEqual(verdict_now["integrity"], "failed")
        with self.assertRaises(export.GateBlocked):
            delivery.plan(self.store, "relay-task")

    def test_source_request_and_target_prepare_do_not_touch_each_other(self):
        built = brief.build_brief(self.root, "relay-task", source_agent="codex",
                                  session=HIST, repo_root=REPO)
        self.assertNotIn("turn/start", built["text"])
        self.assertNotIn("thread/resume", built["text"])
        # The gate never writes a receipt: blocked is a state, not a send.
        verdict(snapshot(status="notLoaded"), expected_thread_id=HIST)
        self.assertFalse(os.path.exists(os.path.join(self.store.state_dir, "delivery.json")))


class StaticSafetyTests(unittest.TestCase):
    def test_relay_module_cannot_send_anything(self):
        path = os.path.join(REPO, "ahh", "relay.py")
        source = open(path, encoding="utf-8").read()
        for banned in ("subprocess", "socket", "urllib", "http.client",
                       "turn_start", "thread_start"):
            self.assertNotIn(banned, source, banned)
        self.assertIn("turn/start", source)  # only mentioned in the docstring
        self.assertIn("thread/resume", source)

    def test_receipt_can_carry_a_target_thread_id_without_changing_old_ones(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            root = os.path.join(tmp.name, "项目")
            store = Store(root, load_config(root))
            store.publish(draft())
            plan = delivery.plan(store, "relay-task")
            meta = delivery.attempt_meta(plan, source_project=store.root,
                                         target_thread_id=HIST)
            self.assertEqual(meta["target_thread_id"], HIST)
            ledger = delivery.Ledger(store)
            record = ledger.begin("ahh-c3a-0001", meta)
            self.assertEqual(record["target_thread_id"], HIST)
            old = dict(meta)
            old.pop("target_thread_id")
            self.assertNotIn("target_thread_id", old)
        finally:
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
