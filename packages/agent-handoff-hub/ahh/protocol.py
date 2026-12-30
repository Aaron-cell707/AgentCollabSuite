"""The cross-agent handoff document: normalization, rendering, parsing.

Design constraints
-----------------
* UTF-8, LF newlines, Markdown so every agent and every human can read it.
* One machine-readable metadata block (a fenced ```ahh-meta JSON), one stable set
  of section headings. Nothing else is parsed by tooling.
* Verified facts carry evidence ids; inferences and unverified claims live in
  separate sections so a new agent cannot mistake the previous agent's self
  assessment for an acceptance result.
"""

from __future__ import annotations

import hashlib
import json
import re

STATUSES = ("PASS", "FAIL", "BLOCKED", "UNVERIFIED")
PROTOCOL = "ahh/1"

SECTIONS = [
    ("goal", "原始目标"),
    ("acceptance", "验收标准"),
    ("constraints", "用户已确认的约束"),
    ("verified", "已验证事实（每条附证据编号）"),
    ("evidence", "证据（命令 / 文件 / 测试）"),
    ("inferred", "原 Agent 的推断（未验证）"),
    ("decisions", "关键技术决策及依据"),
    ("changed_files", "实际修改过的文件（含哈希）"),
    ("tests", "测试命令与结果"),
    ("pending", "尚未完成的任务"),
    ("blockers", "当前失败或权限阻断"),
    ("next_steps", "下一步建议及执行前提"),
    ("reverify", "新会话必须重新检查的内容"),
    ("unverified", "未经验证的陈述"),
]

_META_RE = re.compile(r"```ahh-meta\s*\n(?P<body>.*?)\n```", re.S)
_SECTION_RE = re.compile(r"^## (?P<key>[a-z_]+) \| ", re.M)
_LINE_ENDINGS_RE = re.compile(r"\r\n|\r")
SHA256_HEX_RE = re.compile(r"[0-9a-f]{64}\Z")

#: Meta field holding the integrity digest. Optional: handoffs published before
#: R7-B do not carry it, and they are reported as "unverified", never as failures.
BODY_HASH_FIELD = "body_hash"


class ProtocolError(ValueError):
    pass


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [value]


def _as_dict_list(value, keys) -> list:
    items = _as_list(value)
    out = []
    for item in items:
        if isinstance(item, dict):
            out.append({key: item.get(key) for key in keys if item.get(key) is not None})
        elif isinstance(item, str) and item.strip():
            out.append({keys[0]: item.strip()})
    return out


def normalize_draft(raw: dict, task_id: str | None = None) -> dict:
    """Validate and fill a draft. Unknown keys are dropped, not stored."""
    if not isinstance(raw, dict):
        raise ProtocolError("draft must be a JSON object")
    tid = (raw.get("task_id") or task_id or "").strip()
    if not tid:
        raise ProtocolError("draft is missing task_id")
    title = (raw.get("title") or "").strip()
    if not title:
        raise ProtocolError("draft is missing title")
    status = (raw.get("status") or "UNVERIFIED").strip().upper()
    if status not in STATUSES:
        raise ProtocolError("status must be one of %s, got %r" % (", ".join(STATUSES), status))
    doc = {
        "task_id": tid,
        "title": title,
        "status": status,
        "goal": _as_list(raw.get("goal")),
        "acceptance": _as_list(raw.get("acceptance")),
        "constraints": _as_list(raw.get("constraints")),
        "verified": _as_dict_list(raw.get("verified"), ("fact", "evidence")),
        "evidence": _as_dict_list(raw.get("evidence"), ("id", "kind", "ref", "result")),
        "inferred": _as_list(raw.get("inferred")),
        "decisions": _as_dict_list(raw.get("decisions"), ("decision", "rationale")),
        "changed_files": [str(item) for item in _as_list(raw.get("changed_files"))],
        "tests": _as_dict_list(raw.get("tests"), ("command", "result", "evidence")),
        "pending": _as_list(raw.get("pending")),
        "blockers": _as_list(raw.get("blockers")),
        "next_steps": _as_list(raw.get("next_steps")),
        "reverify": _as_list(raw.get("reverify")),
        "unverified": _as_list(raw.get("unverified")),
        "session": (raw.get("session") or "").strip() or None,
        "model": (raw.get("model") or "").strip() or None,
        "context": raw.get("context") if isinstance(raw.get("context"), dict) else None,
        "generated_by": (raw.get("generated_by") or "").strip() or None,
    }
    return doc


def _fmt_scalar(value) -> str:
    if value is None:
        return "(none)"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    return " ".join(line.strip() for line in text.split("\n") if line.strip()) if text else "(none)"


def _bullets(items) -> list[str]:
    lines = []
    for item in items:
        lines.append("- " + _fmt_scalar(item))
    return lines or ["- (none)"]


def render_body(doc: dict, meta: dict) -> str:
    lines = ["# Handoff — %s" % _fmt_scalar(doc["title"]), ""]

    def section(key: str, body_lines: list[str]) -> None:
        label = dict(SECTIONS)[key]
        lines.append("## %s | %s" % (key, label))
        lines.extend(body_lines or ["- (none)"])
        lines.append("")

    section("goal", _bullets(doc["goal"]))
    section("acceptance", _bullets(doc["acceptance"]))
    section("constraints", _bullets(doc["constraints"]))

    verified_lines = []
    for item in doc["verified"]:
        evidence = item.get("evidence") or []
        if isinstance(evidence, str):
            evidence = [evidence]
        ref = (" [" + ", ".join(str(e) for e in evidence) + "]") if evidence else ""
        verified_lines.append("- " + _fmt_scalar(item.get("fact")) + ref)
    section("verified", verified_lines or ["- (none)"])

    evidence_lines = []
    for item in doc["evidence"]:
        ident = item.get("id") or "-"
        kind = item.get("kind") or "note"
        ref = item.get("ref")
        result = item.get("result")
        text = "- %s (%s): %s" % (ident, kind, _fmt_scalar(ref))
        if result:
            text += " → " + _fmt_scalar(result)
        evidence_lines.append(text)
    section("evidence", evidence_lines or ["- (none)"])

    section("inferred", _bullets(doc["inferred"]))

    decision_lines = []
    for item in doc["decisions"]:
        text = "- " + _fmt_scalar(item.get("decision"))
        if item.get("rationale"):
            text += " — 依据：" + _fmt_scalar(item.get("rationale"))
        decision_lines.append(text)
    section("decisions", decision_lines or ["- (none)"])

    file_lines = []
    for entry in meta.get("files") or []:
        if entry.get("exists"):
            file_lines.append("- %s — sha256:%s — %s bytes" % (entry["path"], entry["sha256"][:16], entry.get("size")))
        else:
            file_lines.append("- %s — MISSING at handoff time" % entry["path"])
    section("changed_files", file_lines or ["- (none)"])

    test_lines = []
    for item in doc["tests"]:
        text = "- %s → %s" % (_fmt_scalar(item.get("command")), _fmt_scalar(item.get("result")))
        if item.get("evidence"):
            text += " [" + _fmt_scalar(item.get("evidence")) + "]"
        test_lines.append(text)
    section("tests", test_lines or ["- (none)"])

    section("pending", _bullets(doc["pending"]))
    section("blockers", _bullets(doc["blockers"]))
    section("next_steps", _bullets(doc["next_steps"]))
    section("reverify", _bullets(doc["reverify"]))
    section("unverified", _bullets(doc["unverified"]))
    return "\n".join(lines).rstrip() + "\n"


def render(doc: dict, meta: dict) -> str:
    header = "<!-- %s -->\n\n" % PROTOCOL.upper()
    fence = "```ahh-meta\n%s\n```\n\n" % json.dumps(meta, ensure_ascii=False, indent=2, sort_keys=True)
    return header + fence + render_body(doc, meta)


def canonical_body(text: str) -> str:
    """Everything outside the ``ahh-meta`` block, with line endings normalized to ``\\n``.

    Only encoding artifacts are normalized: one leading BOM and CRLF / lone CR. Trailing
    spaces, code indentation and leading or trailing blank lines are content, and stay
    hashed exactly as written — an editor that trims them is a real change, not noise to
    be forgiven silently. Unicode is not normalized (NFC/NFD) for the same reason:
    ``U+0065 U+0301`` and ``U+00E9`` must not collapse into one digest.
    """
    if text.startswith("\ufeff"):
        text = text[1:]
    return _LINE_ENDINGS_RE.sub("\n", _META_RE.sub("", text, count=1))


def body_hash(text: str) -> str:
    """sha256 of :func:`canonical_body`: the document's own text, minus its metadata."""
    return hashlib.sha256(canonical_body(text).encode("utf-8")).hexdigest()


def content_digest(meta: dict, body: str) -> str:
    """The value stored in ``meta["body_hash"]``: body plus every other meta field.

    The body enters as its own sha256 inside a JSON envelope, so metadata and text can
    never be confused for one another by moving bytes across the boundary. ``body_hash``
    itself is excluded, which is what keeps the field from having to describe its own
    value. ``sort_keys`` plus compact separators make the serialization byte-identical
    on both the writing and the reading side, for the same inputs.
    """
    payload = {
        "body_sha256": body_hash(body),
        "meta": {key: value for key, value in (meta or {}).items() if key != BODY_HASH_FIELD},
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def content_signature(doc: dict, files: list) -> str:
    payload = {
        "title": doc["title"],
        "status": doc["status"],
        "goal": doc["goal"],
        "acceptance": doc["acceptance"],
        "constraints": doc["constraints"],
        "verified": doc["verified"],
        "evidence": doc["evidence"],
        "inferred": doc["inferred"],
        "decisions": doc["decisions"],
        "changed_files": doc["changed_files"],
        "tests": doc["tests"],
        "pending": doc["pending"],
        "blockers": doc["blockers"],
        "next_steps": doc["next_steps"],
        "reverify": doc["reverify"],
        "unverified": doc["unverified"],
        "files": files,
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def parse(text: str) -> tuple[dict, dict, str]:
    """Return (meta, sections, raw_text). sections maps key -> bullet lines."""
    match = _META_RE.search(text)
    meta = {}
    if match:
        try:
            loaded = json.loads(match.group("body"))
            if isinstance(loaded, dict):
                meta = loaded
        except ValueError:
            meta = {}
    sections: dict[str, list[str]] = {}
    matches = list(_SECTION_RE.finditer(text))
    for index, found in enumerate(matches):
        key = found.group("key")
        start = found.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        chunk = text[start:end]
        bullets = [line[2:].strip() for line in chunk.splitlines() if line.strip().startswith("- ")]
        sections[key] = bullets
    return meta, sections, text


def required_failures(meta: dict) -> list[str]:
    """Structural checks used by resume/verify, independent of the author's claim."""
    failures = []
    for field in ("protocol", "task_id", "title", "status", "generated_at", "generated_by", "files", "content_signature"):
        if field not in meta:
            failures.append("missing meta field: %s" % field)
    if meta.get("protocol") != PROTOCOL:
        failures.append("unsupported protocol: %r" % (meta.get("protocol"),))
    if meta.get("status") not in STATUSES:
        failures.append("invalid status: %r" % (meta.get("status"),))
    return failures
