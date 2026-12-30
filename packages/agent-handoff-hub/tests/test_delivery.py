"""Tests for R8-C2-C restricted delivery (no model is ever started).

Covered here: the cross-process ledger, the one-send rule, the read-only
read-back, and the full send path against the local JSON-RPC stand-in.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from ahh import delivery, export, protocol
from ahh.config import load_config
from ahh.store import Store

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_codex_app_server.py")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
THREAD_ID = "44444444-4444-4444-4444-444444444444"
TURN_ID = "55555555-5555-5555-5555-555555555555"


def draft(task_id, title, status="PASS"):
    return {
        "task_id": task_id,
        "title": title,
        "status": status,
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


def meta_for(root, fingerprint_value="f" * 64, task="alpha"):
    return {
        "task_id": task,
        "revision": 1,
        "source_project": root,
        "source_digest": "d" * 64,
        "target_agent": "codex",
        "target_cwd": root,
        "payload_fingerprint": fingerprint_value,
        "gate_level": "verified",
    }


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "项目 空格")
        self.store = Store(self.root, load_config(self.root))
        self.store.ensure_layout()
        self.ledger = delivery.Ledger(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_attempt_is_persisted_before_any_send(self):
        record = self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.assertEqual(record["delivery_state"], delivery.CONFIRMED)
        with open(self.ledger.path, "r", encoding="utf-8") as handle:
            on_disk = json.load(handle)
        self.assertIn("ahh-c2c-0001", on_disk["attempts"])

    def test_same_attempt_id_is_refused(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        with self.assertRaises(delivery.DuplicateDelivery):
            self.ledger.begin("ahh-c2c-0001", meta_for(self.root))

    def test_in_flight_attempt_blocks_any_other_send(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        with self.assertRaises(delivery.DuplicateDelivery) as caught:
            self.ledger.begin("ahh-c2c-0002", meta_for(self.root, "g" * 64, task="beta"))
        self.assertIn("未完成", str(caught.exception))

    def test_completed_handoff_cannot_be_sent_twice(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.ledger.mark("ahh-c2c-0001", delivery.SUBMITTING)
        self.ledger.mark("ahh-c2c-0001", delivery.ACCEPTED, thread_id=THREAD_ID, turn_id=TURN_ID)
        self.ledger.mark("ahh-c2c-0001", delivery.COMPLETED)
        with self.assertRaises(delivery.DuplicateDelivery):
            self.ledger.begin("ahh-c2c-0002", meta_for(self.root))

    def test_failed_attempt_allows_a_new_attempt(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.ledger.mark("ahh-c2c-0001", delivery.FAILED, error_class="rpc_refused")
        record = self.ledger.begin("ahh-c2c-0002", meta_for(self.root))
        self.assertEqual(record["delivery_state"], delivery.CONFIRMED)

    def test_unknown_blocks_until_a_human_resolves_it(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.ledger.mark("ahh-c2c-0001", delivery.SUBMITTING)
        self.ledger.mark("ahh-c2c-0001", delivery.UNKNOWN, error_class="disconnected")
        with self.assertRaises(delivery.DuplicateDelivery):
            self.ledger.begin("ahh-c2c-0002", meta_for(self.root))
        with self.assertRaises(delivery.DeliveryRefused):
            self.ledger.resolve_unknown("ahh-c2c-0001", resolution="not_delivered",
                                        note="未回查到", confirmed=False)
        self.ledger.resolve_unknown("ahh-c2c-0001", resolution="not_delivered",
                                    note="只读回查两次均无该轮次", confirmed=True)
        record = self.ledger.begin("ahh-c2c-0002", meta_for(self.root))
        self.assertEqual(record["delivery_state"], delivery.CONFIRMED)

    def test_resolving_as_delivered_keeps_the_handoff_blocked(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.ledger.mark("ahh-c2c-0001", delivery.SUBMITTING)
        self.ledger.mark("ahh-c2c-0001", delivery.UNKNOWN)
        self.ledger.resolve_unknown("ahh-c2c-0001", resolution="delivered",
                                    note="回查命中 clientId", confirmed=True)
        with self.assertRaises(delivery.DuplicateDelivery):
            self.ledger.begin("ahh-c2c-0002", meta_for(self.root))

    def test_illegal_transition_is_refused(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        with self.assertRaises(delivery.DeliveryError):
            self.ledger.mark("ahh-c2c-0001", delivery.COMPLETED)

    def test_extra_receipt_fields_are_refused(self):
        meta = dict(meta_for(self.root))
        meta["payload_text"] = "交接正文不该进收据"
        with self.assertRaises(ValueError):
            self.ledger.begin("ahh-c2c-0001", meta)

    def test_receipt_never_contains_the_handoff_body(self):
        record = self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        text = json.dumps(record, ensure_ascii=False)
        self.assertNotIn("AHH 自动交接", text)
        self.assertNotIn("交接快照正文", text)

    def test_client_user_message_id_is_persisted_when_given(self):
        meta = meta_for(self.root)
        meta["client_user_message_id"] = "ahh-c2c-0001"
        record = self.ledger.begin("ahh-c2c-0001", meta)
        self.assertEqual(record["client_user_message_id"], "ahh-c2c-0001")
        self.assertEqual(self.ledger.attempt("ahh-c2c-0001")["client_user_message_id"],
                         "ahh-c2c-0001")

    def test_receipt_from_before_the_field_existed_is_still_readable(self):
        # R8-C2-D's real receipt had no client_user_message_id. It must keep
        # loading exactly as written: no back-fill, no synthesised id.
        old = dict(meta_for(self.root))
        old.update({
            "attempt_id": "ahh-c2c-old0001",
            "delivery_state": delivery.UNKNOWN,
            "error_class": "disconnected",
            "created_at": "2026-11-17T11:04:32Z",
            "updated_at": "2026-11-17T11:04:42Z",
        })
        os.makedirs(self.ledger.state_dir, exist_ok=True)
        with open(self.ledger.path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "attempts": {"ahh-c2c-old0001": old}}, handle)
        record = self.ledger.attempt("ahh-c2c-old0001")
        self.assertIsNotNone(record)
        self.assertEqual(record["delivery_state"], delivery.UNKNOWN)
        self.assertNotIn("client_user_message_id", record)
        self.assertEqual([item["attempt_id"] for item in self.ledger.unknown()],
                         ["ahh-c2c-old0001"])

    def test_old_receipt_does_not_let_readback_claim_the_message(self):
        # Read-back is keyed by the attempt id handed in by the caller, never by
        # a field read out of the receipt. With no matching clientId in history
        # the verdict stays UNKNOWN even if the receipt has no id at all.
        class Stub:
            def thread_read(self, thread_id, *, include_turns=True):
                return {"thread": {"turns": [{"id": TURN_ID, "items": [
                    {"type": "userMessage", "clientId": "somebody-else",
                     "content": [{"type": "text", "text": "other payload"}]}]}]}}

            def turns_list(self, thread_id, limit=5):
                return {"data": []}

            def items_list(self, thread_id, turn_id=None, limit=50):
                return {"data": []}

        old = dict(meta_for(self.root))
        old.update({"attempt_id": "ahh-c2c-old0001", "delivery_state": delivery.UNKNOWN})
        os.makedirs(self.ledger.state_dir, exist_ok=True)
        with open(self.ledger.path, "w", encoding="utf-8", newline="\n") as handle:
            json.dump({"version": 1, "attempts": {"ahh-c2c-old0001": old}}, handle)
        record = self.ledger.attempt("ahh-c2c-old0001")
        verdict, _why = delivery.readback_verdict(
            Stub(), thread_id=THREAD_ID, turn_id=TURN_ID,
            client_user_message_id=record["attempt_id"], payload_text="payload")
        self.assertEqual(verdict, delivery.UNKNOWN)

    def test_corrupt_receipt_is_never_treated_as_empty(self):
        with open(self.ledger.path, "w", encoding="utf-8") as handle:
            handle.write('{"version": 1, "attempts": ')
        with self.assertRaises(delivery.LedgerCorrupt):
            self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        with open(self.ledger.path, "r", encoding="utf-8") as handle:
            self.assertEqual(handle.read()[:8], '{"versio')

    def test_write_failure_keeps_the_previous_receipt_intact(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        with mock.patch.object(delivery, "_replace", side_effect=OSError("disk full")):
            with self.assertRaises(delivery.DeliveryError):
                self.ledger.mark("ahh-c2c-0001", delivery.SUBMITTING)
        record = self.ledger.attempt("ahh-c2c-0001")
        self.assertEqual(record["delivery_state"], delivery.CONFIRMED)
        leftovers = [name for name in os.listdir(self.ledger.state_dir) if ".tmp" in name]
        self.assertEqual(leftovers, [])

    def test_crash_between_start_and_send_is_visible_on_restart(self):
        self.ledger.begin("ahh-c2c-0001", meta_for(self.root))
        self.ledger.mark("ahh-c2c-0001", delivery.SUBMITTING)
        fresh = delivery.Ledger(self.store)
        self.assertEqual([item["attempt_id"] for item in fresh.unfinished()], ["ahh-c2c-0001"])
        with self.assertRaises(delivery.DuplicateDelivery):
            fresh.begin("ahh-c2c-0002", meta_for(self.root, "g" * 64, task="beta"))

    def test_two_processes_cannot_both_begin_the_same_handoff(self):
        script = os.path.join(self.tmp.name, "begin_once.py")
        with open(script, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(
                "import json, os, sys\n"
                "sys.path.insert(0, os.environ['AHH_REPO_CODE'])\n"
                "from ahh import delivery\n"
                "from ahh.config import load_config\n"
                "from ahh.store import Store\n"
                "root, attempt, meta = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])\n"
                "ledger = delivery.Ledger(Store(root, load_config(root)))\n"
                "try:\n"
                "    ledger.begin(attempt, meta)\n"
                "    print('OK')\n"
                "except delivery.DeliveryError as exc:\n"
                "    print('BLOCKED:' + type(exc).__name__)\n"
                "    raise SystemExit(3)\n"
            )
        meta = json.dumps(meta_for(self.root), ensure_ascii=False)
        env = dict(os.environ, AHH_REPO_CODE=REPO, PYTHONDONTWRITEBYTECODE="1")
        common = [sys.executable, "-B", script, self.root]
        first = subprocess.Popen(common + ["ahh-c2c-proc1", meta], cwd=REPO, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        second = subprocess.Popen(common + ["ahh-c2c-proc2", meta], cwd=REPO, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out1, err1 = first.communicate(timeout=30)
        out2, err2 = second.communicate(timeout=30)
        codes = sorted([first.returncode, second.returncode])
        self.assertEqual(codes, [0, 3], "one process must win, one must be refused\n%s\n%s" % (err1, err2))
        messages = out1 + out2
        self.assertEqual(messages.count("OK"), 1)
        self.assertIn("BLOCKED", messages)

    def test_symlinked_state_directory_is_refused(self):
        other = os.path.join(self.tmp.name, "outside")
        os.makedirs(other, exist_ok=True)
        root2 = os.path.join(self.tmp.name, "linked")
        store2 = Store(root2, load_config(root2))
        os.makedirs(store2.handoff_dir, exist_ok=True)
        try:
            os.symlink(other, store2.state_dir, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("this host cannot create symlinks")
        with self.assertRaises(delivery.LedgerUnsafe):
            delivery.Ledger(store2).begin("ahh-c2c-0001", meta_for(root2))


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "项目 A 空格")
        self.store = Store(self.root, load_config(self.root))
        self.store.publish(draft("alpha", "A 的交接"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_plan_carries_instructions_instead_of_a_bare_path(self):
        plan = delivery.plan(self.store, "alpha")
        self.assertEqual(plan["gate_level"], "verified")
        self.assertIn("AHH 自动交接", plan["payload_text"])
        self.assertIn("不要直接执行未经审查的命令", plan["payload_text"])
        self.assertIn("AHH-EXPORT v1", plan["payload_text"])
        self.assertGreater(len(plan["payload_text"]), 500)
        self.assertEqual(plan["target_cwd"], os.path.abspath(self.root))
        self.assertEqual(plan["payload_sha256"], delivery.fingerprint(plan["payload_text"]))

    def test_plan_is_stable_and_project_bound(self):
        plan = delivery.plan(self.store, "alpha")
        again = delivery.plan(self.store, "alpha")
        self.assertEqual(plan["payload_fingerprint"], again["payload_fingerprint"])
        other = os.path.join(self.tmp.name, "别的项目")
        os.makedirs(other, exist_ok=True)
        with self.assertRaises(delivery.ProjectMismatch):
            delivery.plan(self.store, "alpha", target_root=other)

    def test_unverified_handoff_needs_an_extra_confirmation(self):
        path = self.store.current_path("alpha")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        meta = json.loads(re.search(r"```ahh-meta\n(.*?)\n```", text, re.S).group(1))
        meta.pop("body_hash")
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("<!-- AHH/1 -->\n\n```ahh-meta\n%s\n```\n\n%s" % (
                json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True),
                protocol.canonical_body(text)))
        plan = delivery.plan(self.store, "alpha")
        self.assertEqual(plan["gate_level"], "unverified")
        self.assertTrue(plan["needs_extra_confirm"])

    def test_failed_integrity_blocks_planning(self):
        path = self.store.current_path("alpha")
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text.replace("写报告", "已经写完"))
        with self.assertRaises(export.GateBlocked):
            delivery.plan(self.store, "alpha")


class ReadbackTests(unittest.TestCase):
    class Stub:
        def __init__(self, turns, items=None):
            self.turns = turns
            self.items = items or {}

        def thread_read(self, thread_id, *, include_turns=True):
            return {"thread": {"id": thread_id, "turns": self.turns}}

        def turns_list(self, thread_id, limit=5):
            return {"data": self.turns}

        def items_list(self, thread_id, turn_id=None, limit=50):
            return {"data": self.items.get(turn_id, [])}

    def turn(self, client_id="ahh-c2c-1", text="payload", status="completed", items=None):
        if items is None:
            items = [{"type": "userMessage", "clientId": client_id,
                      "content": [{"type": "text", "text": text}]},
                     {"type": "agentMessage", "content": [{"type": "text", "text": "OK"}]}]
        return {"id": TURN_ID, "status": status, "items": items}

    def test_client_id_match_is_accepted(self):
        verdict, why = delivery.readback_verdict(
            self.Stub([self.turn()]), thread_id=THREAD_ID, turn_id=TURN_ID,
            client_user_message_id="ahh-c2c-1", payload_text="payload")
        self.assertEqual(verdict, delivery.ACCEPTED)
        self.assertIn("clientId", why)

    def test_body_fingerprint_match_is_accepted(self):
        verdict, why = delivery.readback_verdict(
            self.Stub([self.turn(client_id="other")]), thread_id=THREAD_ID, turn_id=TURN_ID,
            client_user_message_id=None, payload_text="payload")
        self.assertEqual(verdict, delivery.ACCEPTED)
        self.assertIn("指纹", why)

    def test_turn_without_readable_message_is_not_accepted(self):
        verdict, _why = delivery.readback_verdict(
            self.Stub([self.turn(items=[])]), thread_id=THREAD_ID, turn_id=TURN_ID,
            client_user_message_id="ahh-c2c-1", payload_text="payload")
        self.assertEqual(verdict, delivery.UNKNOWN)

    def test_other_client_id_is_not_accepted(self):
        verdict, _why = delivery.readback_verdict(
            self.Stub([self.turn(client_id="someone-else")]), thread_id=THREAD_ID,
            turn_id=TURN_ID, client_user_message_id="ahh-c2c-1",
            payload_text="different payload")
        self.assertEqual(verdict, delivery.UNKNOWN)

    def test_absent_turn_is_unknown_not_failed(self):
        verdict, why = delivery.readback_verdict(
            self.Stub([]), thread_id=THREAD_ID, turn_id=TURN_ID,
            client_user_message_id="ahh-c2c-1", payload_text="payload")
        self.assertEqual(verdict, delivery.UNKNOWN)
        self.assertIn("不判定为失败", why)

    def test_completed_turn_never_becomes_completed_by_readback(self):
        verdict, _why = delivery.readback_verdict(
            self.Stub([self.turn(status="completed")]), thread_id=THREAD_ID,
            turn_id=TURN_ID, client_user_message_id="ahh-c2c-1", payload_text="payload")
        self.assertEqual(verdict, delivery.ACCEPTED)


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "项目 A 空格")
        self.store = Store(self.root, load_config(self.root))
        self.store.publish(draft("alpha", "A 的交接"))
        self.plan = delivery.plan(self.store, "alpha")
        self.ledger = delivery.Ledger(self.store)
        self.log = os.path.join(self.tmp.name, "fake.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def run_delivery(self, mode, *, client_timeout=3.0, timeout=8.0, plan=None):
        with mock.patch.dict(os.environ, {"AHH_FAKE_MODE": mode, "AHH_FAKE_LOG": self.log}):
            return delivery.execute(
                self.store, plan or self.plan, self.ledger,
                client_factory=lambda: delivery.DeliveryClient(
                    command=[sys.executable, FAKE], timeout=client_timeout),
                timeout=timeout,
            )

    def requests(self, method=None):
        if not os.path.isfile(self.log):
            return []
        with open(self.log, "r", encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
        return [row for row in rows if method is None or row["method"] == method]

    def test_success_path_reaches_completed_with_real_ids(self):
        result = self.run_delivery("turn_ok")
        self.assertEqual(result["state"], delivery.COMPLETED)
        self.assertEqual(result["thread_id"], THREAD_ID)
        self.assertEqual(result["turn_id"], TURN_ID)
        self.assertEqual(result["reply_text"], "AHH_C2C_OK")
        self.assertEqual([state for state in result["states"] if state == delivery.RUNNING],
                         [delivery.RUNNING])
        starts = self.requests("turn/start")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["clientUserMessageId"], result["attempt_id"])
        self.assertEqual(starts[0]["text_sha256"], delivery.fingerprint(self.plan["payload_text"]))
        self.assertEqual(starts[0]["sandboxPolicy"], {"type": "readOnly", "networkAccess": False})
        thread = self.requests("thread/start")[0]
        self.assertEqual(thread["sandbox"], "read-only")
        self.assertEqual(thread["cwd"], self.plan["target_cwd"])
        record = self.ledger.attempt(result["attempt_id"])
        self.assertEqual(record["delivery_state"], delivery.COMPLETED)

    def test_client_id_is_on_disk_at_submitting_and_matches_the_wire(self):
        seen: list[dict] = []

        def on_state(state, snapshot):
            if state == delivery.SUBMITTING:
                seen.append(self.ledger.attempt(snapshot["attempt_id"]))

        with mock.patch.dict(os.environ, {"AHH_FAKE_MODE": "turn_ok", "AHH_FAKE_LOG": self.log}):
            result = delivery.execute(
                self.store, self.plan, self.ledger,
                client_factory=lambda: delivery.DeliveryClient(
                    command=[sys.executable, FAKE], timeout=3.0),
                timeout=8.0, on_state=on_state)

        self.assertEqual(result["state"], delivery.COMPLETED)
        self.assertTrue(seen, "SUBMITTING must be persisted before the send")
        self.assertEqual(seen[0]["client_user_message_id"], result["attempt_id"])
        self.assertEqual(result["client_user_message_id"], result["attempt_id"])
        record = self.ledger.attempt(result["attempt_id"])
        self.assertEqual(record["client_user_message_id"], result["attempt_id"])
        starts = self.requests("turn/start")
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["clientUserMessageId"],
                         record["client_user_message_id"])

    def test_turn_refusal_is_failed_and_never_retried(self):
        result = self.run_delivery("turn_refuse")
        self.assertEqual(result["state"], delivery.FAILED)
        self.assertEqual(result["error_class"], "rpc_refused")
        self.assertEqual(len(self.requests("turn/start")), 1)
        self.assertEqual(self.ledger.attempt(result["attempt_id"])["delivery_state"], delivery.FAILED)

    def test_thread_refusal_sends_no_message(self):
        result = self.run_delivery("thread_refuse")
        self.assertEqual(result["state"], delivery.FAILED)
        self.assertEqual(self.requests("turn/start"), [])

    def test_cwd_mismatch_sends_no_message(self):
        result = self.run_delivery("turn_cwd_mismatch")
        self.assertEqual(result["state"], delivery.FAILED)
        self.assertEqual(result["error_class"], "project_mismatch")
        self.assertEqual(self.requests("turn/start"), [])

    def test_approval_request_is_refused_and_never_completes(self):
        result = self.run_delivery("turn_approval")
        self.assertEqual(result["state"], delivery.UNKNOWN)
        self.assertEqual(result["error_class"], "approval_refused")
        self.assertEqual(len(self.requests("turn/start")), 1)

    def test_error_notification_stays_unknown(self):
        result = self.run_delivery("turn_error")
        self.assertEqual(result["state"], delivery.UNKNOWN)
        self.assertEqual(result["error_class"], "error_notification")

    def test_lost_acknowledgement_is_resolved_by_readback_without_resend(self):
        result = self.run_delivery("turn_ack_lost", client_timeout=1.5, timeout=6.0)
        self.assertEqual(result["state"], delivery.ACCEPTED)
        self.assertEqual(result["readback"]["verdict"], delivery.ACCEPTED)
        self.assertEqual(len(self.requests("turn/start")), 1)

    def test_disconnect_is_unknown_and_never_resent(self):
        result = self.run_delivery("turn_disconnect", client_timeout=2.0, timeout=5.0)
        self.assertEqual(result["state"], delivery.UNKNOWN)
        self.assertEqual(len(self.requests("turn/start")), 1)

    def test_source_change_after_preview_cancels_the_send(self):
        path = self.store.current_path("alpha")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n改了一行\n")
        result = self.run_delivery("turn_ok")
        self.assertEqual(result["state"], delivery.FAILED)
        self.assertEqual(result["error_class"], "source_changed")
        self.assertEqual(self.requests("turn/start"), [])

    def test_second_click_after_completion_is_refused(self):
        first = self.run_delivery("turn_ok")
        self.assertEqual(first["state"], delivery.COMPLETED)
        second = self.run_delivery("turn_ok")
        self.assertIn(second["state"], (delivery.FAILED, delivery.UNKNOWN))
        self.assertEqual(second["error_class"], "receipt_blocked")
        self.assertEqual(len(self.requests("turn/start")), 1)

    def test_unknown_attempt_blocks_another_click(self):
        self.run_delivery("turn_error")
        again = self.run_delivery("turn_ok")
        self.assertEqual(again["error_class"], "receipt_blocked")
        self.assertEqual(len(self.requests("turn/start")), 1)

    def test_a_different_task_is_still_sendable(self):
        first = self.run_delivery("turn_ok")
        self.assertEqual(first["state"], delivery.COMPLETED)
        self.store.publish(draft("beta", "B 的交接"))
        beta_plan = delivery.plan(self.store, "beta")
        second = self.run_delivery("turn_ok", plan=beta_plan)
        self.assertEqual(second["state"], delivery.COMPLETED)
        self.assertNotEqual(first["attempt_id"], second["attempt_id"])
        self.assertEqual(len(self.requests("turn/start")), 2)

    def test_receipt_write_failure_blocks_the_send(self):
        with mock.patch.object(delivery, "_replace", side_effect=OSError("disk full")):
            result = self.run_delivery("turn_ok")
        self.assertEqual(result["error_class"], "receipt_blocked")
        self.assertEqual(self.requests("turn/start"), [])
        self.assertFalse(os.path.exists(self.log), "no request may reach the server")

    def test_corrupt_receipt_blocks_the_send(self):
        os.makedirs(self.ledger.state_dir, exist_ok=True)
        with open(self.ledger.path, "w", encoding="utf-8") as handle:
            handle.write("not json")
        result = self.run_delivery("turn_ok")
        self.assertEqual(result["error_class"], "receipt_blocked")
        self.assertEqual(self.requests("turn/start"), [])


if __name__ == "__main__":
    unittest.main()
