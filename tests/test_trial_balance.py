from dataclasses import replace
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import load_workbook

from tb_autofill import trial_balance
from tb_autofill.models import LedgerRow, Subject


class TrialBalanceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "试算.xlsx"
        self.subject = Subject("test", "=1+1", 2025, 12, "")
        self.rows = [
            LedgerRow("1002", "=1+2", opening=70, debit=30, credit=0, ending=100),
            LedgerRow("1002.01", "合成户", level=2, opening=70, debit=30, credit=0, ending=100),
            LedgerRow("1231", "坏账准备", direction="贷", opening=50, debit=0, credit=20, ending=70),
            LedgerRow("1602", "累计折旧", direction="贷", opening=30, debit=0, credit=20, ending=50),
            LedgerRow("2221", "应交税费", direction="贷", opening=-10, debit=10, credit=0, ending=-20),
            LedgerRow("6602", "管理费用", is_profit_loss=True, opening=0, debit=-5, credit=-5, ending=0),
        ]

    def test_source_validation_precedes_excel(self):
        for invalid in (self.rows[0], replace(self.rows[0], code="9999", year=2024),
                        replace(self.rows[0], code="9999", ending=1), replace(self.rows[0], code="9999", debit=None)):
            with self.subTest(row=invalid), self.assertRaises(ValueError):
                trial_balance.generate(self.path, self.subject, [*self.rows, invalid])
        with self.assertRaisesRegex(ValueError, "不平"):
            trial_balance.generate(self.path, self.subject, self.rows[1:])
        self.assertFalse(self.path.exists())

    def test_code_order_natural_balance_and_signed_movements(self):
        lines, totals = trial_balance._lines(self.subject, self.rows)
        self.assertEqual([item[0] for item in lines], ["1002", "1231", "1602", "2221", "6602"])
        self.assertEqual(lines[3][2:], (10, 0, 10, 0, 20, 0))
        self.assertEqual(totals, (80, 80, 35, 35, 120, 120))

    @unittest.skipUnless(os.name == "nt", "需要 Windows Excel")
    def test_excel_recalculates_and_preserves_literal_names(self):
        try:
            from test_agent_acceptance import excel_probe
        except ImportError:
            from tests.test_agent_acceptance import excel_probe
        ok, detail = excel_probe()
        if not ok:
            self.skipTest(detail)
        trial_balance.generate(self.path, self.subject, self.rows)
        with self.assertRaises(ValueError):
            trial_balance.generate(self.path, self.subject, self.rows)
        book = load_workbook(self.path)
        self.addCleanup(book.close)
        self.assertEqual(book.active["A2"].data_type, "s")
        self.assertEqual(book.active["B6"].value, "=1+2")
        self.assertEqual(book.active["B6"].data_type, "s")
        self.assertEqual(book.active["C11"].data_type, "f")
        result = load_workbook(self.path, data_only=True)
        self.addCleanup(result.close)
        self.assertEqual([cell.value for cell in result.active[11][2:]], [80, 80, 35, 35, 120, 120])
