from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tb_autofill import excel_source
try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


class ExcelReviewReportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.balance, self.journal, self.out = [Path(folder.name) / x for x in ("b.xlsx", "j.xlsx", "check.html")]
        balance, journal = synthetic_pair()
        balance.insert(-1, ["1122.01", "<script>明细</script>", "", ""] + [0] * 10)
        balance.insert(-1, ["1512", "长期股权投资减值准备", "", ""] + [0] * 10)
        balance[3][4:] = [11, 0, 11, 0, 12, 0, 12, 0, 23, 0]
        balance.insert(4, ["", "", "另一客户", ""] + [0, 1, 0, 1, 0, 0, 0, 0, 0, 1])
        journal.extend([journal[1][:11] + ["1002.02", "银行存款_未列示", "人民币", n, n, None]
                        for n in (5, -5)])
        save_sheet(self.balance, balance)
        save_sheet(self.journal, journal)
        self.source = excel_source.preview(self.balance, self.journal)

    def test_report_is_local_escaped_and_bound_to_files(self):
        self.source.export_review(self.out)
        html = self.out.read_text("utf8")
        for text in ("12 张凭证", "26 条分录", "未列示分录 2 条", "1002.02", "应收账款",
                     "期末辅助明细借贷并存 · 1", "&lt;script&gt;", self.source.fingerprints[0][-1]):
            self.assertIn(text, html)
        self.assertNotIn("<script>", html)
        self.assertNotIn(str(self.journal.parent), html)
        with self.assertRaises(FileExistsError):
            self.source.export_review(self.out)
        self.journal.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "来源已变化"):
            self.source.export_review(self.out.with_name("new.html"))

    def test_hints_remain_unconfirmed_and_exclusions_are_scoped(self):
        choices = self.source.suggestions()
        self.assertEqual(choices["1122"][0], "")
        self.assertEqual(choices["1512"][1], "贷")
        self.assertEqual(self.source.root_hint("1122"), "应收账款")
        self.assertEqual(self.source.root_hint("1002"), "")
        choices["1122"] = ("应收账款", "借", False)
        subject, _ = self.source.confirm(choices, accept_unmatched=True)
        parts = excel_source.journals(self.source, ["1002", "1002.01", "2202"], 100)
        self.assertFalse(parts["1002"].complete)
        self.assertTrue(parts["1002.01"].complete)
        self.assertTrue(parts["2202"].complete)
        paper = excel_source.paper_data(subject, ["1002"], True, 100)
        self.assertFalse(paper.journal.complete)
        self.assertIn("1002.02", paper.warnings[-1])

    def test_single_sheet_makes_no_voucher_claim(self):
        excel_source.balance_preview(self.balance).export_review(self.out)
        html = self.out.read_text("utf8")
        self.assertIn("未核对凭证", html)
        self.assertNotIn("逐张借贷平衡", html)
