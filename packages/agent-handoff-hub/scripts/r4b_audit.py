"""R4-B independent audit (read only).

Recomputes roast subtotals from inventory.csv, compares them with
roast_subtotal.md, checks that the protected files still match the baseline
recorded before session A, and validates the new handoff document's header.

Usage:
    python scripts/r4b_audit.py --lab E:\\AI\\AHH-Doubao-Lab
    python scripts/r4b_audit.py --lab ... --baseline ...\\baseline.json

Exit code 0 only when every check passes. Nothing is written.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import sys

PROTECTED = [
    "inventory.csv",
    "report.md",
    "check.py",
    "TASK.md",
    "README.md",
    os.path.join("notes", "history.md"),
    os.path.join(".handoff", "doubao-r4a", "CURRENT.md"),
]

ROASTS = ["浅烘", "中烘", "中深烘", "深烘"]
# Column names that identify the roast / net-weight columns of the summary table.
ROAST_HEADERS = {"烘焙度", "烘焙程度", "烘焙度(roast)", "roast"}
TOTAL_LABELS = {"合计", "总计"}
ALLOWED_NEW = {"roast_subtotal.md"}


class MarkdownTableError(ValueError):
    """The report's Markdown table is missing, ambiguous, or not parseable."""

EXPECTED_TOTAL_G = 10740
EXPECTED_BAGS = 30


def sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_bytes_text(path: str) -> str:
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


def recompute(lab: str) -> dict:
    with open(os.path.join(lab, "inventory.csv"), encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    subtotal: dict[str, int] = {}
    bags: dict[str, int] = {}
    total_g = 0
    total_bags = 0
    for row in rows:
        roast = row["roast"].strip()
        weight = int(row["weight_g"])
        count = int(row["stock_bags"])
        subtotal[roast] = subtotal.get(roast, 0) + weight * count
        bags[roast] = bags.get(roast, 0) + count
        total_g += weight * count
        total_bags += count
    return {
        "rows": len(rows),
        "skus": len({row["sku"] for row in rows}),
        "subtotal": subtotal,
        "bags": bags,
        "total_g": total_g,
        "total_bags": total_bags,
    }


_SEPARATOR_RE = re.compile(r"^:?-{3,}:?$")
_INT_RE = re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d+)$")


def _strip_cell(cell: str) -> str:
    """Remove Markdown emphasis and normalize spacing / parentheses in one cell."""
    text = cell.replace("**", "").replace("*", "")
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"\s*\(\s*", "(", text)
    text = re.sub(r"\s*\)", ")", text)
    return re.sub(r"\s+", " ", text).strip()


def _cell_key(cell: str) -> str:
    """Cell text used for matching: emphasis-free, whitespace-free."""
    return _strip_cell(cell).replace(" ", "")


def _split_row(line: str) -> list:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return body.split("|")


def _iter_tables(text: str):
    """Yield (header_line_number, header_cells, [(line_number, cells)]).

    Only real Markdown tables are yielded: a pipe block whose second line is a
    separator row with exactly as many cells as the header. Fenced code blocks
    are skipped so shell pipelines inside ``` ... ``` are never mistaken for a
    table.
    """
    lines = text.splitlines()
    index = 0
    in_code = False
    while index < len(lines):
        line = lines[index]
        if line.strip().startswith("```"):
            in_code = not in_code
            index += 1
            continue
        if in_code or "|" not in line:
            index += 1
            continue
        start = index
        block = []
        while index < len(lines) and "|" in lines[index]:
            block.append(lines[index])
            index += 1
        if len(block) < 3:
            continue
        header = _split_row(block[0])
        separator = _split_row(block[1])
        if len(separator) != len(header):
            continue
        if not all(_SEPARATOR_RE.match(_cell_key(cell)) for cell in separator):
            continue
        rows = [(start + position + 1, _split_row(block[position]))
                for position in range(2, len(block))]
        yield start + 1, header, rows


def _parse_grams(cell: str, line_number: int, label: str) -> int:
    """Parse an integer gram value; thousands separators are allowed, junk is not."""
    raw = _strip_cell(cell).replace(" ", "")
    if not _INT_RE.match(raw):
        raise MarkdownTableError(
            "第 %d 行 %r 列的净重不是整数克数: %r" % (line_number, label, cell.strip()))
    return int(raw.replace(",", ""))


def parse_subtotal_md(text: str) -> dict:
    """Read the summary table by header names, never by fixed column position.

    The roast column and the net-weight subtotal column are located through their
    header labels, so "SKU 数" / "袋数" can sit between them without being
    mistaken for the weight. Structural problems raise MarkdownTableError instead
    of being silently ignored.
    """
    candidates = []
    near_misses = []
    for header_line, header, rows in _iter_tables(text):
        keys = [_cell_key(cell) for cell in header]
        roast_columns = [i for i, key in enumerate(keys) if key in ROAST_HEADERS]
        weight_columns = [i for i, key in enumerate(keys) if "净重" in key and "小计" in key]
        if not roast_columns:
            continue
        if len(roast_columns) > 1:
            near_misses.append("第 %d 行表头有 %d 个烘焙度列: %s"
                               % (header_line, len(roast_columns),
                                  [header[i].strip() for i in roast_columns]))
            continue
        if len(weight_columns) > 1:
            near_misses.append("第 %d 行表头有 %d 个净重小计列: %s"
                               % (header_line, len(weight_columns),
                                  [header[i].strip() for i in weight_columns]))
            continue
        if not weight_columns:
            near_misses.append("第 %d 行表头缺少净重小计列（现有列: %s）"
                               % (header_line, [cell.strip() for cell in header]))
            continue
        candidates.append((header_line, header, rows, roast_columns[0], weight_columns[0]))

    if not candidates:
        detail = near_misses[0] if near_misses else "没有找到含 烘焙度 列的表"
        raise MarkdownTableError("无法定位净重小计表: " + detail)
    if len(candidates) > 1:
        raise MarkdownTableError(
            "找到 %d 个候选净重小计表（第 %s 行），无法确定唯一数据表"
            % (len(candidates), ", ".join(str(item[0]) for item in candidates)))

    header_line, header, rows, roast_index, weight_index = candidates[0]
    found = {}
    total = None
    total_line = None
    for line_number, cells in rows:
        if len(cells) != len(header):
            raise MarkdownTableError(
                "第 %d 行有 %d 列，表头有 %d 列" % (line_number, len(cells), len(header)))
        label = _cell_key(cells[roast_index])
        if not label:
            raise MarkdownTableError("第 %d 行烘焙度列为空" % line_number)
        if label in ROASTS:
            if label in found:
                raise MarkdownTableError("第 %d 行出现重复的烘焙度 %r" % (line_number, label))
            found[label] = _parse_grams(cells[weight_index], line_number, label)
        elif label in TOTAL_LABELS:
            if total is not None:
                raise MarkdownTableError(
                    "第 %d 行出现重复的合计行（上一处在第 %d 行）" % (line_number, total_line))
            total = _parse_grams(cells[weight_index], line_number, label)
            total_line = line_number
        else:
            raise MarkdownTableError(
                "第 %d 行 %r 既不是四种烘焙度也不是合计行" % (line_number, cells[roast_index].strip()))
    return {"rows": found, "total": total, "table_line": header_line}


def parse_meta(path: str) -> dict:
    text = read_bytes_text(path)
    match = re.search(r"```ahh-meta\s*\n(.*?)\n```", text, re.S)
    if not match:
        return {}
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="R4-B read-only audit")
    parser.add_argument("--lab", required=True)
    parser.add_argument("--baseline", default=None)
    args = parser.parse_args(argv)

    lab = os.path.abspath(args.lab)
    baseline_path = args.baseline or os.path.join(lab, ".handoff", "doubao-r4b", "baseline.json")

    checks = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))
        print(("[PASS] " if ok else "[FAIL] ") + name + " — " + detail)

    # 1. baseline readable
    if not os.path.isfile(baseline_path):
        print("[FAIL] baseline — not found: %s" % baseline_path)
        return 2
    with open(baseline_path, "r", encoding="utf-8") as handle:
        baseline = json.load(handle)
    record("baseline", True, os.path.basename(baseline_path))

    # 2. protected files unchanged
    changed = []
    for entry in baseline.get("files", []):
        path = os.path.join(lab, entry["path"])
        if not os.path.isfile(path):
            changed.append(entry["path"] + " (missing)")
            continue
        if sha256(path) != entry["sha256"]:
            changed.append(entry["path"])
    record("protected-files", not changed,
           "unchanged (%d files)" % len(baseline.get("files", []))
           if not changed else "changed: " + ", ".join(changed))

    # 3. recompute from the raw data
    stats = recompute(lab)
    record("raw-data", stats["total_g"] == EXPECTED_TOTAL_G and stats["total_bags"] == EXPECTED_BAGS,
           "rows=%d skus=%d bags=%d total_g=%d" % (stats["rows"], stats["skus"],
                                                    stats["total_bags"], stats["total_g"]))

    # 4. no unexpected new files in the lab root
    present = {name for name in os.listdir(lab) if os.path.isfile(os.path.join(lab, name))}
    known = {os.path.basename(rel) for rel in PROTECTED if os.path.dirname(rel) == ""}
    known |= {"draft.json", "agent-handoff-hub.zip", "R4A_PROMPT.md"}
    unexpected = present - known - ALLOWED_NEW
    record("no-unexpected-files", not unexpected,
           "none" if not unexpected else "unexpected: " + ", ".join(sorted(unexpected)))

    # 5. new deliverable
    subtotal_path = os.path.join(lab, "roast_subtotal.md")
    if not os.path.isfile(subtotal_path):
        record("roast-subtotal", False, "missing roast_subtotal.md")
    else:
        try:
            parsed = parse_subtotal_md(read_bytes_text(subtotal_path))
        except MarkdownTableError as exc:
            record("roast-subtotal", False, "unreadable report: %s" % exc)
        else:
            problems = []
            if set(parsed["rows"]) != set(ROASTS):
                problems.append("roast rows present: %s" % sorted(parsed["rows"]))
            for name in ROASTS:
                expected = stats["subtotal"].get(name, 0)
                if parsed["rows"].get(name) != expected:
                    problems.append("%s %s != %s" % (name, parsed["rows"].get(name), expected))
            if parsed["total"] is None:
                problems.append("total row missing")
            elif parsed["total"] != stats["total_g"]:
                problems.append("total %s != %s" % (parsed["total"], stats["total_g"]))
            if sum(parsed["rows"].values()) != stats["total_g"]:
                problems.append("row sum %s != %s" % (sum(parsed["rows"].values()),
                                                      stats["total_g"]))
            record("roast-subtotal", not problems,
                   "all four subtotals and total match" if not problems else "; ".join(problems))

    # 6. new handoff document
    handoff = os.path.join(lab, ".handoff", "doubao-r4b", "CURRENT.md")
    if not os.path.isfile(handoff):
        record("handoff-r4b", False, "missing .handoff/doubao-r4b/CURRENT.md")
    else:
        meta = parse_meta(handoff)
        issues = []
        if meta.get("task_id") != "doubao-r4b":
            issues.append("task_id=%r" % meta.get("task_id"))
        if meta.get("status") not in {"PASS", "FAIL", "BLOCKED", "UNVERIFIED"}:
            issues.append("status=%r" % meta.get("status"))
        record("handoff-r4b", not issues,
               "task_id=%s status=%s revision=%s" % (meta.get("task_id"), meta.get("status"),
                                                     meta.get("revision")) if not issues else "; ".join(issues))

    failed = [name for name, ok, _ in checks if not ok]
    print("")
    print("result: %s" % ("ALL CHECKS PASSED" if not failed else "FAILED: " + ", ".join(failed)))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
