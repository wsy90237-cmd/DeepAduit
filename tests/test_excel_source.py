from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from tb_autofill import agent, dxn, excel_source, matching, workbook
from tb_autofill.models import TargetField


def save_sheet(path, rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    book.save(path)
    book.close()


def synthetic_pair():
    debit = [10, None, 10, None, 12, None, 12, None, 22, None]
    credit = [None, 10, None, 10, None, 12, None, 12, None, 22]
    balance = [
        excel_source.BALANCE_HEADER,
        [""] * 4 + ["借方", "贷方"] * 5,
        ["1002.01", "合成账户", "", ""] + debit,
        ["", "", "客户:01 合成", "部门:02 合成"] + debit,
        ["2202", "应付账款", "", ""] + credit,
        ["", "合计", "", "", 10, 10, 10, 10, 12, 12, 12, 12, 22, 22],
    ]
    journal = [excel_source.JOURNAL_HEADER]
    for month in range(1, 13):
        head = ["合成公司", date(2025, month, 1).isoformat(), f"2025.{month}", "记", "01",
                "已过账", "", "", "", "", "合成摘要"]
        journal.append(head + ["1002.01", "银行存款_合成账户", "人民币", 1, 1, None])
        journal.append(head + ["2202", "应付账款", "人民币", 1, None, 1])
    return balance, journal


class ExcelSourceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.paths = [Path(directory.name) / name for name in ("余额.xlsx", "凭证.xlsx")]
        self.balance, self.journal = synthetic_pair()

    def preview(self):
        for path, rows in zip(self.paths, (self.balance, self.journal)):
            save_sheet(path, rows)
        return excel_source.preview(*self.paths)

    def test_streamed_missing_trailing_credit(self):
        for path, rows in zip(self.paths, (self.balance, self.journal)):
            book = Workbook(write_only=True)
            sheet = book.create_sheet()
            for row in rows:
                sheet.append(row)
            book.save(path)
        self.assertEqual(len(excel_source.preview(*self.paths).entries), 24)

    def test_full_flow_preserves_direction_and_excludes_auxiliary_from_totals(self):
        source = self.preview()
        subject, rows = source.confirm(source.suggestions())
        self.assertEqual((subject.name, subject.year, subject.month), ("合成公司", 2025, 12))
        self.assertEqual([row.code for row in rows], ["1002", "1002.01", "2202"])
        self.assertEqual(rows[1].path, "银行存款/合成账户")
        self.assertEqual((rows[0].opening, rows[0].ending, rows[2].ending), (10, 22, 22))
        self.assertEqual(rows[2].direction, "贷")
        self.assertIsNone(rows[0].period_amount)
        with patch.object(dxn, "DxnLedgerDB", side_effect=AssertionError("不能访问鼎信诺")):
            self.assertEqual(dxn.read_ledger(subject), rows)
            lines = dxn.read_journal(subject, "1002", limit=5)
            self.assertEqual([item.month for item in lines], [12, 11, 10, 9, 8])
            self.assertFalse(lines.complete)
            self.assertEqual(len(dxn.read_journals(subject, ["1002.01"])["1002.01"]), 12)
            paper = dxn.read_paper_data(subject, ["1002"])
            self.assertEqual(paper.rows, tuple(rows[:2]))
            self.assertEqual(len(paper.journal), 12)
            self.assertEqual(len(paper.auxiliary), 1)
            self.assertEqual(paper.auxiliary[0].ending, Decimal(22))
            self.assertTrue(dxn.validate_paper_data_source(paper))
        targets = [TargetField("TB", "D3", "银行存款", "ending"),
                   TargetField("TB", "C4", "应付账款", "opening"),
                   TargetField("TB", "B4", "应付账款", "opening", basis="audited")]
        results = matching.match_fields(targets, rows)
        self.assertEqual([item.amount for item in results], [22, 10, None])

    def test_replacement_invalidates_confirmation_journals_paper_and_tb(self):
        source = self.preview()
        subject, rows = source.confirm(source.suggestions())
        paper = dxn.read_paper_data(subject, ["1002"])
        self.journal[1][10] = "摘要变动"
        save_sheet(self.paths[1], self.journal)
        self.assertFalse(dxn.validate_paper_data_source(paper))
        with self.assertRaisesRegex(ValueError, "重新导入"):
            source.confirm(source.suggestions())
        with self.assertRaisesRegex(ValueError, "重新导入"):
            dxn.read_journal(subject, "1002")
        with self.assertRaisesRegex(ValueError, "重新导入"):
            workbook.write_results(None, [], None, rows=rows, source_subject=subject)
        snapshot = agent.ProjectSnapshot(subject, tuple(rows), subject.label, "", "元", ("ending",), None, (), ())
        with self.assertRaisesRegex(agent.StaleContextError, "重新导入"):
            snapshot.context().ensure_current()

    def test_missing_root_name_requires_confirmation_and_affects_version(self):
        self.balance.insert(-1, ["1122.01", "合成明细", "", ""] + [0] * 10)
        source = self.preview()
        choices = source.suggestions()
        with self.assertRaisesRegex(ValueError, "1122"):
            source.confirm(choices)
        choices["1122"] = ("应收账款", "借", False)
        subject, rows = source.confirm(choices)
        self.assertEqual(rows[2].name, "应收账款")
        choices["1122"] = ("应收账款", "贷", False)
        self.assertNotEqual(subject.id, source.confirm(choices)[0].id)

    def test_balance_only_scope_reloads_and_does_not_claim_journal_coverage(self):
        save_sheet(self.paths[0], self.balance)
        source = excel_source.balance_preview(self.paths[0])
        choices = source.suggestions()
        with self.assertRaisesRegex(ValueError, "公司全称"):
            source.confirm(choices)
        source.company, source.year = "合成公司", 2025
        subject, rows = source.confirm(choices)
        self.assertEqual(dxn.read_ledger(subject), rows)
        source.year = 2024
        self.assertNotEqual(subject.id, source.confirm(choices)[0].id)
        with self.assertRaisesRegex(ValueError, "凭证序时簿"):
            dxn.read_paper_data(subject, ["1002"], with_journal=True)
        paper = dxn.read_paper_data(subject, ["1002"], with_journal=False)
        self.assertIsNone(paper.journal)
        self.assertTrue(dxn.validate_paper_data_source(paper))
        self.paths[0].write_bytes(b"changed")
        self.assertFalse(dxn.validate_paper_data_source(paper))

    def test_unlisted_reversals_require_explicit_exclusion(self):
        self.journal.extend([self.journal[1][:11] + ["1001", "库存现金", "人民币", amount, amount, None]
                             for amount in (1, -1)])
        source = self.preview()
        self.assertEqual(len(source.unmatched), 2)
        with self.assertRaisesRegex(ValueError, "未匹配"):
            source.confirm(source.suggestions())
        subject, rows = source.confirm(source.suggestions(), accept_unmatched=True)
        self.assertNotIn("1001", [row.code for row in rows])
        self.assertTrue(any("未匹配" in note for note in dxn.read_paper_data(subject, ["1002"]).warnings))

    def test_rejects_mixed_or_unbalanced_sources(self):
        for table, index, col, value, message in (
                ("journal", 1, 0, "其他单位", "单一公司"),
                ("journal", 1, 5, "未过账", "已过账"),
                ("journal", 1, 2, "2025.2", "期间"),
                ("journal", 1, 12, "银行存款_冲突", "名称"),
                ("journal", 1, 15, 2, "借贷不平"),
                ("journal", 1, 13, "外币", "人民币"),
                ("balance", 2, 8, "=10+2", "金额"),
                ("balance", 2, 12, 11, "期末"),
                ("balance", 3, 2, "", "归属"),
                ("balance", 5, 8, 13, "累计")):
            with self.subTest(message=message):
                self.balance, self.journal = synthetic_pair()
                getattr(self, table)[index][col] = value
                with self.assertRaisesRegex(ValueError, message):
                    self.preview()
        self.balance, self.journal = synthetic_pair()
        self.journal[1][15] = self.journal[2][16] = 2
        with self.assertRaisesRegex(ValueError, "发生额"):
            self.preview()

    def test_rejects_duplicate_parent_or_unreconciled_auxiliary(self):
        self.balance.insert(-1, ["1002", "银行存款", "", ""] + [0] * 10)
        with self.assertRaisesRegex(ValueError, "上级"):
            self.preview()
        self.balance.pop(-2)
        self.balance[3][4] = self.balance[3][6] = 5
        self.balance[3][12] = 17
        with self.assertRaisesRegex(ValueError, "辅助核算"):
            self.preview()
