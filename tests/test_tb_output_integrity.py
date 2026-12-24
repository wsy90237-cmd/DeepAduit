import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from openpyxl import Workbook

from tb_autofill import workbook
from tb_autofill.models import TargetField


class TBOutputIntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "source.xlsx"
        self.output = self.source.with_name("result.xlsx")
        self.book = Workbook()
        self.addCleanup(self.book.close)
        self.sheet = self.book.active
        self.sheet.title = "TB"
        self.book.save(self.source)

    def test_missing_text_and_half_cent_off_writes_fail(self):
        writes = [(TargetField("TB", "E9", "银行存款", "ending"), Decimal(100))]
        for value in (None, "100", 100.005):
            with self.subTest(value=value):
                self.sheet["E9"] = value
                self.book.save(self.output)
                with self.assertRaisesRegex(ValueError, "TB!E9"):
                    workbook.verify_output(self.source, self.output, writes)

    def test_totals_compare_in_yuan_and_require_numeric_cache(self):
        scan = SimpleNamespace(fields=[
            TargetField("TB", cell, label, "ending", is_formula=True, unit_factor=Decimal(10000))
            for cell, label in (("D9", "资产总计"), ("D20", "负债和所有者权益总计"))
        ])
        self.sheet["D9"] = self.sheet["D20"] = 1
        self.book.save(self.source)
        before = workbook.tb_balance_checks(self.source, scan)
        for value, expected in ((0.999999, Decimal("0.01")), ("1", None)):
            with self.subTest(value=value):
                self.sheet["D20"] = value
                self.book.save(self.output)
                after = workbook.tb_balance_checks(self.output, scan)
                self.assertEqual(after[0][-1], expected)
                with self.assertRaises(workbook.TBBalanceRegression):
                    workbook.guard_tb_balance(before, after)
