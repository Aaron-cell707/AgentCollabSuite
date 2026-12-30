"""Reproducible acceptance demo. Runs entirely inside a temporary directory.

    python scripts/demo_acceptance.py

It exercises: init -> tier transitions with de-duplication -> save -> verify ->
drift detection -> resume brief. No host configuration is touched.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ahh.cli import main as cli  # noqa: E402


def run(argv, stdin: str | None = None) -> str:
    out = io.StringIO()
    old_stdin = sys.stdin
    if stdin is not None:
        sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(out):
            code = cli(argv)
    finally:
        sys.stdin = old_stdin
    text = out.getvalue().rstrip()
    print("$ ahh %s" % " ".join(argv))
    print(text if text else "(no output)")
    print("  exit=%d" % code)
    print()
    return text


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = os.path.join(tmp, "demo-project")
        os.makedirs(root)
        with open(os.path.join(root, "notes.txt"), "w", encoding="utf-8") as handle:
            handle.write("演示文件 v1\n")

        print("project root: %s\n" % root)
        run(["--root", root, "init"])

        print("--- pressure tiers (simulated native data, one session) ---")
        for tokens in (30000, 65000, 75000, 81000, 86000):
            run(["--root", root, "check", "--tokens", str(tokens), "--window", "100000", "--session", "demo-s"])

        print("--- compaction/clear re-arms the latch ---")
        run(["--root", root, "check", "--tokens", "20000", "--window", "100000", "--session", "demo-s"])
        run(["--root", root, "check", "--tokens", "66000", "--window", "100000", "--session", "demo-s"])

        print("--- no data at all degrades to UNKNOWN ---")
        run(["--root", root, "check", "--host", "none"])

        print("--- save a handoff ---")
        draft = {
            "task_id": "demo-task",
            "title": "隔离测试：保存与恢复",
            "status": "UNVERIFIED",
            "goal": ["验证 CURRENT.md 的生成、复核与恢复"],
            "acceptance": ["新会话能识别已完成与未验证内容"],
            "constraints": ["不修改 Codex / DSH 全局配置"],
            "verified": [{"fact": "单元测试通过", "evidence": ["E1"]}],
            "evidence": [{"id": "E1", "kind": "command", "ref": "python -m unittest", "result": "OK"}],
            "inferred": ["宿主字段可能变化"],
            "decisions": [{"decision": "取最后一次请求的 input+output", "rationale": "累计值不代表当前压力"}],
            "changed_files": ["notes.txt"],
            "tests": [{"command": "python -m unittest", "result": "pass", "evidence": "E1"}],
            "pending": ["真实宿主端到端演练"],
            "blockers": [],
            "next_steps": ["先运行 verify 再继续"],
            "reverify": ["rollout 是否仍有 token_usage_record"],
            "unverified": ["豆包端到端自动监测未验证"],
        }
        draft_path = os.path.join(tmp, "draft.json")
        with open(draft_path, "w", encoding="utf-8") as handle:
            json.dump(draft, handle, ensure_ascii=False)
        run(["--root", root, "save", "--input", draft_path, "--json"])

        print("--- same content again is not republished ---")
        run(["--root", root, "save", "--input", draft_path])

        print("--- verify before trusting PASS ---")
        run(["--root", root, "verify", "--task", "demo-task"])

        print("--- drift after the handoff is detected ---")
        with open(os.path.join(root, "notes.txt"), "w", encoding="utf-8") as handle:
            handle.write("演示文件 v2\n")
        run(["--root", root, "verify", "--task", "demo-task"])

        print("--- resume brief ---")
        run(["--root", root, "resume", "--task", "demo-task"])
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
