"""Secret scrubbing for handoff documents.

A handoff file is meant to be portable and may be read by another agent, another
machine, or a human. Keys, bearer tokens and private keys must never land in it.
Redaction is applied to every string in a draft before hashing or writing.
"""

from __future__ import annotations

import re

_TOKEN_PATTERNS = [
    # PEM private keys
    (re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
     "[REDACTED:PRIVATE_KEY]"),
    # Well-known key shapes
    (re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|glpat-[A-Za-z0-9_-]{16,})\b"),
     "[REDACTED:TOKEN]"),
    # Authorization headers
    (re.compile(r"(?i)\b(authorization\s*:\s*bearer\s+|bearer\s+)[A-Za-z0-9._\-+/=]{16,}"),
     r"\1[REDACTED]"),
    # key=value style secrets, keep the key name so context survives
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret|password|passwd|token)\b"
                r"(\s*[:=]\s*)([\"']?)[^\s\"',}]{12,}\3"),
     r"\1\2\3[REDACTED]\3"),
]

_MAX_HITS = 50


def redact_text(text: str) -> tuple[str, list[str]]:
    """Return (clean_text, list_of_redaction_labels)."""
    if not isinstance(text, str):
        return text, []
    hits: list[str] = []

    def _sub(match, label):
        hits.append(label)
        return label

    clean = text
    for pattern, replacement in _TOKEN_PATTERNS:
        def _repl(m, _r=replacement, _p=pattern):
            hits.append(_p.pattern[:24])
            if "\\1" in _r:
                return m.expand(_r)
            return _r

        clean = pattern.sub(_repl, clean)
        if len(hits) > _MAX_HITS:
            break
    return clean, hits


def redact_tree(value):
    """Recursively redact every string in a JSON-like structure.

    Returns (new_value, hits) without mutating the input.
    """
    hits: list[str] = []

    def walk(node):
        if isinstance(node, str):
            clean, found = redact_text(node)
            hits.extend(found)
            return clean
        if isinstance(node, list):
            return [walk(item) for item in node]
        if isinstance(node, dict):
            return {key: walk(item) for key, item in node.items()}
        return node

    return walk(value), hits


def looks_sensitive(text: str) -> bool:
    clean, hits = redact_text(text)
    return bool(hits) or clean != text
