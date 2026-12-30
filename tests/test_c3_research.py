"""C3 研究与工作区：多来源引用、冲突标注、文件预览与版本差异。"""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tb_autofill import knowledge, permissions, research, workspace_tools


class ResearchTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.library = knowledge.LocalLibrary(self.root / "knowledge.sqlite3")
        self.doc = self.root / "审计口径说明.txt"
        self.doc.write_text("货币资金审定数应当取自银行对账单，不得直接采用账面余额。", encoding="utf-8")
        self.library.import_file(self.doc)
        self.evidence = [{
            "source": "授权目录/银行对账单", "title": "银行对账单 2025-12",
            "date": "2026-01-08", "locator": "第 1 页",
            "excerpt": "2025 年 12 月 31 日银行存款余额 1,280,000.00 元。",
        }]

    def test_multi_source_collect_separates_knowledge_and_evidence(self):
        bundle = research.collect("货币资金 银行存款 审定数", library=self.library,
                                  evidence=self.evidence, internal=True)
        self.assertTrue(bundle["knowledge_refs"])
        self.assertEqual(len(bundle["project_evidence"]), 1)
        self.assertTrue(all(item["citation_id"].startswith("K") for item in bundle["knowledge_refs"]))
        self.assertTrue(all(item["citation_id"].startswith("E") for item in bundle["project_evidence"]))
        self.assertIn("知识参考仅作背景", " ".join(bundle["notices"]))
        proof = bundle["project_evidence"][0]
        self.assertEqual(proof["date"], "2026-01-08")
        self.assertEqual(proof["locator"], "第 1 页")
        self.assertEqual(proof["source"], "授权目录/银行对账单")

    def test_library_entries_default_to_knowledge_not_evidence(self):
        hits = research.from_library(self.library, "银行对账单")
        self.assertTrue(hits)
        self.assertTrue(all(item["kind"] == "knowledge" for item in hits))
        bundle = research.collect("银行对账单", library=self.library, internal=False)
        self.assertEqual(bundle["project_evidence"], [])
        self.assertTrue(bundle["knowledge_refs"])

    def test_conflicts_show_opposite_conclusions_and_numbers(self):
        entries = [
            {"citation_id": "K1", "kind": "knowledge", "source": "口径说明", "title": "审定口径",
             "date": "2026-01-01", "locator": "第 2 段",
             "excerpt": "货币资金审定数应当取自银行对账单，不得采用账面余额。"},
            {"citation_id": "E1", "kind": "evidence", "source": "账套余额", "title": "科目余额表",
             "date": "2026-01-09", "locator": "第 3 行",
             "excerpt": "货币资金审定数可以采用账面余额 1,280,000.00 元。"},
            {"citation_id": "E2", "kind": "evidence", "source": "银行函证", "title": "回函",
             "date": "2026-01-10", "locator": "第 1 页",
             "excerpt": "银行存款余额 1,300,000.00 元，与账面余额不一致。"},
        ]
        groups = research.conflicts(entries)
        self.assertTrue(groups)
        self.assertTrue(any(group["reason"] == "结论相互否定" for group in groups))
        self.assertTrue(any(group["reason"] == "关键数值不一致" for group in groups))
        for group in groups:
            self.assertEqual(len(group["claims"]), 2)
            for claim in group["claims"]:
                self.assertIn("source", claim)
                self.assertIn("date", claim)
                self.assertIn("locator", claim)

    def test_preview_is_readonly_with_source_date_and_limit_notice(self):
        before = self.doc.read_text(encoding="utf-8")
        result = research.preview(self.doc)
        self.assertTrue(result["ok"])
        self.assertIn("银行对账单", result["excerpt"])
        self.assertEqual(Path(result["source"]).name, self.doc.name)
        self.assertTrue(result["date"])
        self.assertEqual(self.doc.read_text(encoding="utf-8"), before)
        big = self.root / "大表.txt"
        big.write_text("明细行\n" * 4000, encoding="utf-8")
        limited = research.preview(big, max_chars=500)
        self.assertTrue(limited["limited"])
        self.assertLessEqual(len(limited["excerpt"]), 500)
        missing = research.preview(self.root / "不存在.txt")
        self.assertFalse(missing["ok"])

    def test_diff_texts_reports_change_positions(self):
        diff = research.diff_texts("第一行\n第二行\n第三行", "第一行\n改过的第二行\n第三行\n新增行")
        self.assertTrue(diff["changed"])
        self.assertEqual(len(diff["changes"]), 2)
        self.assertEqual(diff["changes"][0]["type"], "修改")
        self.assertEqual(diff["changes"][0]["before_lines"], [2])
        self.assertEqual(diff["changes"][0]["after_lines"], [2])
        self.assertEqual(diff["changes"][1]["type"], "新增")
        self.assertEqual(diff["changes"][1]["after_lines"], [4])
        self.assertFalse(research.diff_texts("相同", "相同")["changed"])

    def test_diff_files_and_diff_records(self):
        old = self.root / "旧版.txt"
        new = self.root / "新版.txt"
        old.write_text("结论：审定数留空。\n", encoding="utf-8")
        new.write_text("结论：审定数取自银行回函。\n", encoding="utf-8")
        report = research.diff_files(old, new)
        self.assertTrue(report["ok"])
        self.assertTrue(report["diff"]["changed"])
        self.assertEqual(report["before"]["source"], str(old.resolve()))
        self.assertTrue(report["after"]["date"])
        rec = research.diff_records(
            {"金额": 100, "状态": "待核", "项目": {"主体": "甲"}},
            {"金额": 200, "状态": "待核", "项目": {"主体": "甲", "期间": "2025"}})
        self.assertEqual([c["field"] for c in rec["changes"]], ["金额", "项目.期间"])
        self.assertEqual(rec["changes"][0]["type"], "修改")
        self.assertEqual(rec["changes"][1]["type"], "新增")

    def test_bundle_combines_citations_conflicts_and_diff_without_mixing(self):
        result = research.bundle(
            "货币资金 审定数", library=self.library, evidence=self.evidence,
            conflict_entries=[
                {"citation_id": "E1", "kind": "evidence", "source": "账套", "title": "TB",
                 "date": "2026-01-09", "locator": "余额表", "excerpt": "金额应当计入 100 元。"},
                {"citation_id": "E2", "kind": "evidence", "source": "回函", "title": "函证",
                 "date": "2026-01-10", "locator": "第 1 页", "excerpt": "金额不应计入 100 元。"},
            ],
            before={"合计": 100}, after={"合计": 200})
        self.assertTrue(result["knowledge_refs"])
        self.assertEqual(len(result["project_evidence"]), 1)
        self.assertTrue(result["conflicts"])
        self.assertTrue(result["diff"]["changed"])
        self.assertIn("知识参考仅作背景", " ".join(result["notices"]))

    def test_workspace_preview_is_readonly_and_shows_source_date(self):
        before = self.doc.read_text(encoding="utf-8")
        result = workspace_tools.execute(self.root, permissions.Permissions("只读"),
                                         lambda _: True, "preview", self.doc.name)
        self.assertIn("来源：", result)
        self.assertIn("日期：", result)
        self.assertIn("银行对账单", result)
        self.assertEqual(self.doc.read_text(encoding="utf-8"), before)

    def test_broken_library_does_not_block_other_sources(self):
        class Broken:
            def search(self, *args, **kwargs):
                raise RuntimeError("本地库不可用")

        result = research.collect("银行存款 审定数", library=Broken(), evidence=self.evidence,
                                  internal=False)
        self.assertEqual(len(result["project_evidence"]), 1)
        self.assertEqual(result["knowledge_refs"], [])


if __name__ == "__main__":
    unittest.main()
