"""Tiny JSON-RPC stand-in for `codex app-server`, used only by tests.

Default behaviour is the R8-C1 read-only surface (`initialize`, `thread/list`).
Delivery tests opt into a turn scenario with ``AHH_FAKE_MODE``:

* ``turn_ok``             thread/start + turn/start + started/completed events
* ``turn_refuse``         turn/start answered with a JSON-RPC error
* ``thread_refuse``       thread/start answered with a JSON-RPC error
* ``turn_cwd_mismatch``   thread/start reports a different cwd
* ``turn_ack_lost``       turn is recorded but the turn/start reply is withheld
* ``turn_disconnect``     stdout closes right after the turn/start reply
* ``turn_approval``       server asks for approval; it must never be granted
* ``turn_error``          an error notification arrives after the turn starts

Every request is appended to ``AHH_FAKE_LOG`` (one JSON object per line) when
that variable is set, so a test can count real sends instead of trusting the
client's own bookkeeping.
"""

import hashlib
import json
import os
import sys
import time

THREAD_ID = "44444444-4444-4444-4444-444444444444"
TURN_ID = "55555555-5555-5555-5555-555555555555"
HIST_ID = "66666666-6666-6666-6666-666666666666"
HIST_SECOND_ID = "77777777-7777-7777-7777-777777777777"
HIST_NAME = "同名历史会话"
HIST_CWD = r"E:\lab\项目"


def _hist_status(mode):
    if mode in ("hist_not_loaded", "hist_desktop_locked"):
        return {"type": "notLoaded"}
    if mode == "hist_active":
        return {"type": "active", "activeFlags": ["waitingOnApproval"]}
    if mode == "hist_system_error":
        return {"type": "systemError"}
    return {"type": "idle"}


def _hist_thread(mode, thread_id=HIST_ID):
    cwd = r"E:\lab\另一个项目" if mode == "hist_cwd_mismatch" else HIST_CWD
    raw_direct = False if mode in ("hist_resume_no_input", "hist_not_loaded",
                                   "hist_desktop_locked") else True
    return {"id": thread_id, "sessionId": thread_id, "name": HIST_NAME,
            "cwd": cwd, "updatedAt": "2026-11-17T10:00:00Z",
            "status": _hist_status(mode), "canAcceptDirectInput": raw_direct,
            "ephemeral": False, "preview": "历史会话预览不该被使用"}


def _log(entry):
    path = os.environ.get("AHH_FAKE_LOG", "").strip()
    if not path:
        return
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")


def _send(payload):
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _notify(method, params):
    _send({"jsonrpc": "2.0", "method": method, "params": params})


def _text_sha(text):
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def _user_message(text, client_id):
    return {
        "type": "userMessage",
        "clientId": client_id,
        "content": [{"type": "text", "text": text}],
    }


def _agent_message(text):
    return {"type": "agentMessage", "content": [{"type": "text", "text": text}]}


def _turn(text, client_id, status="completed"):
    return {
        "id": TURN_ID,
        "status": status,
        "items": [_user_message(text, client_id), _agent_message("AHH_C2C_OK")],
    }


def main() -> int:
    mode = os.environ.get("AHH_FAKE_MODE", "normal")
    state = {"cwd": "", "text": "", "client_id": "", "turn_started": False}
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        method = message.get("method")
        ident = message.get("id")
        params = message.get("params") or {}

        if method == "initialize":
            reply = {"jsonrpc": "2.0", "id": ident,
                     "result": {"userAgent": "fake-codex/0.0", "codexHome": "fake"}}
            _send(reply)
            continue
        if method is None:
            continue  # a response from the client (e.g. refusing an approval)

        entry = {"method": method, "id": ident,
                 "cwd": params.get("cwd"), "threadId": params.get("threadId"),
                 "clientUserMessageId": params.get("clientUserMessageId"),
                 "sandbox": params.get("sandbox"),
                 "sandboxPolicy": params.get("sandboxPolicy"),
                 "model": params.get("model"),
                 "approvalPolicy": params.get("approvalPolicy"),
                 "excludeTurns": params.get("excludeTurns")}
        blocks = params.get("input") or []
        if blocks and isinstance(blocks[0], dict):
            entry["text_sha256"] = _text_sha(blocks[0].get("text"))
        _log(entry)

        if method == "thread/list":
            if mode == "timeout":
                time.sleep(3600)
                continue
            cwd = params.get("cwd") or r"E:\lab\项目"
            if mode == "bad":
                reply = {"jsonrpc": "2.0", "id": ident, "result": {"data": "nope"}}
            elif mode.startswith("hist_"):
                data = [] if mode == "hist_missing" else [_hist_thread(mode)]
                if mode == "hist_duplicate_names":
                    data.append(_hist_thread(mode, HIST_SECOND_ID))
                reply = {"jsonrpc": "2.0", "id": ident, "result": {"data": data}}
            else:
                reply = {"jsonrpc": "2.0", "id": ident, "result": {"data": [
                    {"id": "11111111-1111-1111-1111-111111111111",
                     "sessionId": "11111111-1111-1111-1111-111111111111",
                     "name": "本项目未加载会话", "cwd": cwd, "updatedAt": "2026-11-16T05:00:00Z",
                     "status": {"type": "notLoaded"}, "canAcceptDirectInput": False,
                     "preview": "不该被 UI 显示的对话片段"},
                    {"id": "22222222-2222-2222-2222-222222222222",
                     "sessionId": "22222222-2222-2222-2222-222222222222",
                     "name": "本项目已加载会话", "cwd": cwd, "updatedAt": "2026-11-16T06:00:00Z",
                     "status": {"type": "idle"}, "canAcceptDirectInput": True},
                    {"id": "33333333-3333-3333-3333-333333333333",
                     "sessionId": "33333333-3333-3333-3333-333333333333",
                     "name": "别的项目", "cwd": r"E:\lab\另一个项目", "updatedAt": "2026-11-16T07:00:00Z",
                     "status": {"type": "notLoaded"}, "canAcceptDirectInput": False},
                ]}}
            _send(reply)
            continue

        if method == "thread/start":
            if mode == "thread_refuse":
                _send({"jsonrpc": "2.0", "id": ident,
                       "error": {"code": -32000, "message": "thread refused by fake"}})
                continue
            cwd = params.get("cwd") or ""
            state["cwd"] = (cwd + "\\wrong") if mode == "turn_cwd_mismatch" else cwd
            _send({"jsonrpc": "2.0", "id": ident, "result": {
                "thread": {"id": THREAD_ID, "cwd": state["cwd"],
                           "status": {"type": "idle"}, "turns": []},
                "cwd": state["cwd"],
                "sandbox": {"type": "readOnly", "networkAccess": False},
                "approvalPolicy": "never",
            }})
            continue

        if method == "turn/start":
            text = ""
            if blocks and isinstance(blocks[0], dict):
                text = str(blocks[0].get("text") or "")
            state["text"] = text
            state["client_id"] = params.get("clientUserMessageId") or ""
            # ``turn_ack_lost`` still records the turn on the "server": that is
            # exactly the ambiguous case read-back must resolve without resending.
            state["turn_started"] = mode != "turn_refuse"
            if mode == "turn_refuse":
                _send({"jsonrpc": "2.0", "id": ident,
                       "error": {"code": -32000, "message": "turn refused by fake"}})
                continue
            if mode == "turn_ack_lost":
                continue  # recorded on the "server", reply never arrives
            _send({"jsonrpc": "2.0", "id": ident, "result": {
                "turn": {"id": TURN_ID, "status": "inProgress"}}})
            if mode == "turn_disconnect":
                sys.stdout.close()
                return 0
            _notify("turn/started", {"threadId": THREAD_ID,
                                     "turn": {"id": TURN_ID, "status": "inProgress"}})
            if mode == "turn_approval":
                _send({"jsonrpc": "2.0", "id": "approval-1",
                       "method": "item/commandExecution/requestApproval",
                       "params": {"threadId": THREAD_ID, "turnId": TURN_ID}})
                continue
            if mode == "turn_error":
                _notify("error", {"threadId": THREAD_ID, "message": "fake failure"})
                continue
            _notify("item/agentMessage/delta",
                    {"threadId": THREAD_ID, "turnId": TURN_ID, "delta": "AHH_C2C_OK"})
            _notify("turn/completed", {"threadId": THREAD_ID,
                                       "turn": _turn(text, state["client_id"])})
            continue

        if method == "thread/loaded/list":
            data = [HIST_ID] if mode == "hist_desktop_locked" else []
            _send({"jsonrpc": "2.0", "id": ident, "result": {"data": data}})
            continue

        if method == "thread/resume":
            requested = str(params.get("threadId") or "")
            if mode == "hist_resume_fail":
                _send({"jsonrpc": "2.0", "id": ident,
                       "error": {"code": -32000, "message": "resume refused by fake"}})
                continue
            returned = HIST_SECOND_ID if mode == "hist_resume_id_mismatch" else (requested or HIST_ID)
            thread = _hist_thread(mode, returned)
            sandbox_type = "readOnly" if mode == "hist_source_readonly" else "workspaceWrite"
            _send({"jsonrpc": "2.0", "id": ident, "result": {
                "thread": thread,
                "cwd": thread["cwd"],
                "model": "gpt-6.1-sol",
                "sandbox": {"type": sandbox_type, "networkAccess": False,
                            "writableRoots": [HIST_CWD]},
                "approvalPolicy": "never",
            }})
            continue

        if method == "thread/read":
            if mode.startswith("hist_"):
                if mode == "hist_missing":
                    _send({"jsonrpc": "2.0", "id": ident,
                           "error": {"code": -32000, "message": "thread not found"}})
                    continue
                thread = _hist_thread(mode, str(params.get("threadId") or HIST_ID))
                _send({"jsonrpc": "2.0", "id": ident,
                       "result": {"thread": thread, "readState": None}})
                continue
            turns = []
            if state["turn_started"] and mode not in ("turn_approval", "turn_error",
                                                      "turn_disconnect"):
                turns = [_turn(state["text"], state["client_id"])]
            _send({"jsonrpc": "2.0", "id": ident, "result": {
                "thread": {"id": THREAD_ID, "cwd": state["cwd"] or params.get("threadId"),
                           "turns": turns}}})
            continue

        if method == "thread/turns/list":
            turns = []
            if state["turn_started"] and mode not in ("turn_approval", "turn_error",
                                                      "turn_disconnect"):
                turns = [_turn(state["text"], state["client_id"])]
            _send({"jsonrpc": "2.0", "id": ident, "result": {"data": turns}})
            continue

        if method == "thread/items/list":
            items = []
            if state["turn_started"]:
                items = [_user_message(state["text"], state["client_id"]),
                         _agent_message("AHH_C2C_OK")]
            _send({"jsonrpc": "2.0", "id": ident, "result": {"data": items}})
            continue

        _send({"jsonrpc": "2.0", "id": ident,
               "error": {"message": "unsupported method"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
