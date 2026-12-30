"""Regression tests for scripts/r4b_audit.py (R4-B-FIX).

The audit must locate the net-weight subtotal column by its header label, not by
"the first number after the roast name". A ``SKU 数`` or ``袋数`` column sitting
between ``烘焙度`` and ``净重小计（g）`` must not be mistaken for the weight, and a
bold ``**合计**`` row must still be parsed.

Every audit test builds its own isolated lab under a temporary directory. The
real R4-B handoff in E:\\AI\\AHH-Doubao-Lab is never read or written here.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import r4b_audit  # noqa: E402

INVENTORY_CSV = (
    "sku,bean,process,roast,weight_g,stock_bags\n"
    "CM-01,哥伦比亚 慧兰,水洗,中烘,340,6\n"
    "ET-02,埃塞俄比亚 耶加雪菲,水洗,浅烘,250,4\n"
    "BR-03,巴西 喜拉多,半日晒,中烘,1000,2\n"
    "GT-04,危地马拉 安提瓜,水洗,中深烘,340,3\n"
    "KE-05,肯尼亚 涅里,水洗,浅烘,250,5\n"
    "CR-06,哥斯达黎加 塔拉珠,蜜处理,中烘,340,2\n"
    "ID-07,印尼 曼特宁,湿刨,深烘,1000,1\n"
    "PE-08,秘鲁 昌查马约,水洗,中烘,250,4\n"
    "RW-09,卢旺达 基伍,水洗,浅烘,250,3\n"
)

GOOD_MD = """# 按烘焙度净重小计

## 一、四组小计与合计

| 烘焙度 | SKU 数 | 袋数 | 净重小计（g） |
| --- | --- | --- | --- |
| 浅烘 | 3 | 12 | 3000 |
| 中烘 | 4 | 14 | 5720 |
| 中深烘 | 1 | 3 | 1020 |
| 深烘 | 1 | 1 | 1000 |
| 合计 | 9 | 30 | 10740 |
"""

BOLD_MD = """# 按烘焙度净重小计

| 烘焙度 | SKU 数 | 袋数 | 净重小计（g） |
| --- | --- | --- | --- |
| **浅烘** | 3 | 12 | **3,000** |
| **中烘** | 4 | 14 | **5,720** |
| **中深烘** | 1 | 3 | **1,020** |
| **深烘** | 1 | 1 | **1,000** |
| **合计** | **9** | **30** | **10,740** |
"""

OTHER_FILES = {
    "report.md": "# 汇总报告\n\n净重 10740 g，30 袋，9 个 SKU。\n",
    "check.py": "# 夹具用只读校验脚本，内容不参与审计逻辑。\n",
    "TASK.md": "# 任务\n\n按烘焙度拆分净重小计。\n",
    "README.md": "# 说明\n\n虚构样例。\n",
    os.path.join("notes", "history.md"): "# 历史快照（过期）\n",
    os.path.join(".handoff", "doubao-r4a", "CURRENT.md"): "# 旧交接文件\n",
}

HANDOFF_META = {
    "protocol": "ahh/1",
    "task_id": "doubao-r4b",
    "status": "PASS",
    "revision": 1,
    "files": [],
}


def _write(path: str, text: str) -> None:
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class FixtureLab:
    """An isolated copy of the R4-B lab layout, disposable per test."""

    def __init__(self, subtotal_md: str):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="r4b-audit-")
        self.lab = os.path.join(self._tmpdir.name, "lab")
        os.makedirs(self.lab)

        _write(os.path.join(self.lab, "inventory.csv"), INVENTORY_CSV)
        for relative, text in OTHER_FILES.items():
            _write(os.path.join(self.lab, relative), text)
        _write(os.path.join(self.lab, "roast_subtotal.md"), subtotal_md)

        protected = ["inventory.csv"] + sorted(OTHER_FILES)
        entries = []
        for relative in protected:
            path = os.path.join(self.lab, relative)
            entries.append({
                "path": relative.replace("\\", "/"),
                "sha256": _sha256_file(path),
                "size": os.path.getsize(path),
            })
        _write(
            os.path.join(self.lab, ".handoff", "doubao-r4b", "baseline.json"),
            json.dumps({"lab": self.lab, "files": entries}, ensure_ascii=False, indent=2),
        )
        handoff = (
            "<!-- AHH/1 -->\n\n```ahh-meta\n"
            + json.dumps(HANDOFF_META, ensure_ascii=False, indent=2)
            + "\n```\n\n# Handoff — 夹具\n\n## goal | 原始目标\n- 夹具\n"
        )
        _write(os.path.join(self.lab, ".handoff", "doubao-r4b", "CURRENT.md"), handoff)

    def close(self) -> None:
        self._tmpdir.cleanup()


def run_audit(lab: str) -> tuple:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = r4b_audit.main(["--lab", lab])
    return code, buffer.getvalue()


class SubtotalParserTests(unittest.TestCase):
    """Unit level: the parser must read values from the file, never constants."""

    def test_net_weight_column_wins_over_sku_and_bag_counts(self):
        parsed = r4b_audit.parse_subtotal_md(GOOD_MD)
        self.assertEqual(parsed["rows"]["浅烘"], 3000)
        self.assertEqual(parsed["rows"]["中烘"], 5720)
        self.assertEqual(parsed["rows"]["中深烘"], 1020)
        self.assertEqual(parsed["rows"]["深烘"], 1000)
        self.assertEqual(parsed["total"], 10740)

    def test_values_come_from_the_file_not_from_constants(self):
        text = (
            "| 烘焙度 | SKU 数 | 袋数 | 净重小计（g） |\n"
            "| --- | --- | --- | --- |\n"
            "| 浅烘 | 2 | 8 | 2500 |\n"
            "| 中烘 | 1 | 1 | 900 |\n"
            "| 中深烘 | 1 | 1 | 340 |\n"
            "| 深烘 | 1 | 1 | 500 |\n"
            "| 合计 | 5 | 11 | 4240 |\n"
        )
        parsed = r4b_audit.parse_subtotal_md(text)
        self.assertEqual(parsed["rows"], {"浅烘": 2500, "中烘": 900, "中深烘": 340, "深烘": 500})
        self.assertEqual(parsed["total"], 4240)

    def test_bold_cells_and_thousand_separators(self):
        parsed = r4b_audit.parse_subtotal_md(BOLD_MD)
        self.assertEqual(parsed["rows"], {"浅烘": 3000, "中烘": 5720, "中深烘": 1020, "深烘": 1000})
        self.assertEqual(parsed["total"], 10740)

    def test_weight_column_may_sit_before_the_counts(self):
        text = (
            "| 烘焙度 | 净重小计（g） | 袋数 | SKU 数 |\n"
            "| --- | --- | --- | --- |\n"
            "| 浅烘 | 3000 | 12 | 3 |\n"
            "| 中烘 | 5720 | 14 | 4 |\n"
            "| 中深烘 | 1020 | 3 | 1 |\n"
            "| 深烘 | 1000 | 1 | 1 |\n"
            "| 合计 | 10740 | 30 | 9 |\n"
        )
        parsed = r4b_audit.parse_subtotal_md(text)
        self.assertEqual(parsed["rows"]["浅烘"], 3000)
        self.assertEqual(parsed["total"], 10740)

    def test_detail_tables_are_ignored_and_code_fences_are_skipped(self):
        text = (
            GOOD_MD
            + "\n### 浅烘 — 3000 g / 12 袋\n\n"
            "| SKU | 品名 | 处理法 | 单袋(g) | 袋数 | 小计(g) |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| ET-02 | 耶加雪菲 | 水洗 | 250 | 4 | 1000 |\n"
            "\n```powershell\n"
            "Import-Csv .\\inventory.csv | Group-Object roast | ForEach-Object { \"x\" }\n"
            "```\n"
        )
        parsed = r4b_audit.parse_subtotal_md(text)
        self.assertEqual(parsed["rows"]["浅烘"], 3000)
        self.assertEqual(len(parsed["rows"]), 4)

    def test_missing_net_weight_column_is_rejected(self):
        text = (
            "| 烘焙度 | SKU 数 | 袋数 | 净重（g） |\n"
            "| --- | --- | --- | --- |\n"
            "| 浅烘 | 3 | 12 | 3000 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(text)
        self.assertIn("缺少净重小计列", str(caught.exception))

    def test_duplicate_weight_columns_are_rejected(self):
        text = (
            "| 烘焙度 | 净重小计（g） | 净重小计（kg） |\n"
            "| --- | --- | --- |\n"
            "| 浅烘 | 3000 | 3 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(text)
        self.assertIn("净重小计列", str(caught.exception))

    def test_duplicate_roast_is_rejected(self):
        text = (
            "| 烘焙度 | SKU 数 | 净重小计（g） |\n"
            "| --- | --- | --- |\n"
            "| 浅烘 | 3 | 3000 |\n"
            "| 浅烘 | 1 | 1000 |\n"
            "| 合计 | 4 | 4000 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(text)
        self.assertIn("重复的烘焙度", str(caught.exception))

    def test_duplicate_total_row_is_rejected(self):
        text = (
            "| 烘焙度 | SKU 数 | 净重小计（g） |\n"
            "| --- | --- | --- |\n"
            "| 浅烘 | 3 | 3000 |\n"
            "| 合计 | 3 | 3000 |\n"
            "| 合计 | 3 | 3000 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(text)
        self.assertIn("重复的合计行", str(caught.exception))

    def test_non_integer_weight_is_rejected(self):
        for bad in ("3000.5", "abc", "-3000", "", "3,00"):
            with self.subTest(value=bad):
                text = (
                    "| 烘焙度 | SKU 数 | 净重小计（g） |\n"
                    "| --- | --- | --- |\n"
                    "| 浅烘 | 3 | %s |\n" % bad
                )
                with self.assertRaises(r4b_audit.MarkdownTableError):
                    r4b_audit.parse_subtotal_md(text)

    def test_unknown_roast_label_is_rejected(self):
        text = (
            "| 烘焙度 | SKU 数 | 净重小计（g） |\n"
            "| --- | --- | --- |\n"
            "| 浅烘 | 3 | 3000 |\n"
            "| 特烘 | 1 | 500 |\n"
            "| 合计 | 4 | 3500 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(text)
        self.assertIn("既不是四种烘焙度", str(caught.exception))

    def test_two_candidate_tables_are_rejected(self):
        table = (
            "| 烘焙度 | 净重小计（g） |\n"
            "| --- | --- |\n"
            "| 浅烘 | 3000 |\n"
            "| 合计 | 3000 |\n"
        )
        with self.assertRaises(r4b_audit.MarkdownTableError) as caught:
            r4b_audit.parse_subtotal_md(table + "\n" + table)
        self.assertIn("无法确定唯一数据表", str(caught.exception))


class AuditFixtureTests(unittest.TestCase):
    """End to end: the six checks against an isolated lab."""

    def make_lab(self, subtotal_md: str) -> str:
        fixture = FixtureLab(subtotal_md)
        self.addCleanup(fixture.close)
        return fixture.lab

    def test_good_report_passes_all_checked_items(self):
        code, output = run_audit(self.make_lab(GOOD_MD))
        self.assertEqual(code, 0, output)
        self.assertIn("[PASS] roast-subtotal", output)
        self.assertIn("[PASS] protected-files", output)
        self.assertIn("result: ALL CHECKS PASSED", output)

    def test_bold_report_passes(self):
        code, output = run_audit(self.make_lab(BOLD_MD))
        self.assertEqual(code, 0, output)
        self.assertIn("[PASS] roast-subtotal", output)

    def test_tampered_weight_fails_the_audit(self):
        tampered = GOOD_MD.replace("| 中烘 | 4 | 14 | 5720 |", "| 中烘 | 4 | 14 | 5700 |")
        self.assertNotEqual(tampered, GOOD_MD)
        code, output = run_audit(self.make_lab(tampered))
        self.assertEqual(code, 1, output)
        self.assertIn("[FAIL] roast-subtotal", output)
        self.assertIn("中烘 5700 != 5720", output)

    def test_missing_weight_column_fails_the_audit(self):
        text = (
            "| 烘焙度 | SKU 数 | 袋数 | 净重（g） |\n"
            "| --- | --- | --- | --- |\n"
            "| 浅烘 | 3 | 12 | 3000 |\n"
            "| 中烘 | 4 | 14 | 5720 |\n"
            "| 中深烘 | 1 | 3 | 1020 |\n"
            "| 深烘 | 1 | 1 | 1000 |\n"
            "| 合计 | 9 | 30 | 10740 |\n"
        )
        code, output = run_audit(self.make_lab(text))
        self.assertEqual(code, 1, output)
        self.assertIn("[FAIL] roast-subtotal", output)
        self.assertIn("unreadable report", output)

    def test_total_disagreeing_with_groups_fails_the_audit(self):
        text = GOOD_MD.replace("| 合计 | 9 | 30 | 10740 |", "| 合计 | 9 | 30 | 10000 |")
        code, output = run_audit(self.make_lab(text))
        self.assertEqual(code, 1, output)
        self.assertIn("total 10000 != 10740", output)

    def test_missing_roast_row_fails_the_audit(self):
        text = "\n".join(
            line for line in GOOD_MD.splitlines() if not line.startswith("| 深烘 ")
        ) + "\n"
        code, output = run_audit(self.make_lab(text))
        self.assertEqual(code, 1, output)
        self.assertIn("[FAIL] roast-subtotal", output)

    def test_audit_writes_nothing_into_the_lab(self):
        lab = self.make_lab(GOOD_MD)
        before = sorted(os.path.join(dirpath, name)
                        for dirpath, _, names in os.walk(lab) for name in names)
        sizes = {path: os.path.getsize(path) for path in before}
        code, _ = run_audit(lab)
        after = sorted(os.path.join(dirpath, name)
                       for dirpath, _, names in os.walk(lab) for name in names)
        self.assertEqual(code, 0)
        self.assertEqual(before, after)
        self.assertEqual(sizes, {path: os.path.getsize(path) for path in after})


if __name__ == "__main__":
    unittest.main()
