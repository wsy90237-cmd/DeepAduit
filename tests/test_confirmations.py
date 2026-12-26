"""Synthetic confirmation drafts, source checks and reclassification."""
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from docx import Document
from openpyxl import load_workbook
from tb_autofill import confirmations as cf
from tb_autofill.models import AuxiliaryBalanceRow, LedgerRow, PaperData, Subject


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "draft"
        roots, auxiliary, checks = [], [], []
        for code, name, side, values in [
            ("1122", "应收账款", "借", [("客户:甲", -11), ("客户:甲", 1), ("项目:乙", -3)]),
            ("2202", "应付账款", "贷", [("供应商:乙", -17)]),
            ("1002", "银行存款", "借", [("银行账户:甲", 12)])]:
            roots.append(LedgerRow(code, name, name, side, ending=Decimal(sum(x[1] for x in values))))
            for i, (label, amount) in enumerate(values):
                auxiliary.append(AuxiliaryBalanceRow(code, name, "excel", "项目", str(i), label,
                                                     side, ending=Decimal(amount)))
            checks.append(dict(account_code=code, type_code="excel", status="matched"))
        self.snapshot = SimpleNamespace(subject=Subject("1", "合成公司", 2024, 2, "demo"),
                                        install_path="", rows=roots)
        def scoped(subject, codes, *args, **kwargs):
            return PaperData(rows=tuple(r for r in roots if r.code in codes),
                             auxiliary=tuple(v for v in auxiliary if v.account_code in codes),
                             auxiliary_checks=tuple(checks))
        read = patch.object(cf.dxn, "read_paper_data", side_effect=scoped)
        self.addCleanup(read.stop)
        read.start()
        verify = patch.object(cf.dxn, "validate_paper_data_source", return_value=True)
        self.addCleanup(verify.stop)
        self.verify = verify.start()

    def test_group_before_reclass_and_keep_uncertain_rows(self):
        folder, n, _ = cf.generate(self.snapshot, self.dest, {"trade", "bank", "reclass"})
        self.assertEqual(n, 4)
        self.assertEqual(len(list(folder.glob("*.docx"))), 3)
        wb = load_workbook(folder / "生成清单.xlsx")
        self.addCleanup(wb.close)
        adj = list(wb["重分类建议"].values)[1:]
        self.assertEqual({row[2:6] for row in adj},
                         {(-10, "应收账款", "预收账款", 10), (-17, "预付账款", "应付账款", 17)})
        self.assertEqual(wb["待核"]["B2"].value, "项目:乙")
        self.assertEqual(wb["函证清单"]["G2"].value, "2024-02-29")
        for path in folder.glob("*.docx"):
            self.assertIn("未发出", Document(path).paragraphs[1].text)
        with self.assertRaises(FileExistsError):
            cf.generate(self.snapshot, self.dest, {"bank"})

    def test_stale_source_never_delivered(self):
        self.verify.return_value = False
        with self.assertRaisesRegex(ValueError, "来源"):
            cf.generate(self.snapshot, self.dest, {"reclass"})
        self.assertFalse(list(self.dest.parent.iterdir()))

    def test_reclassification_only(self):
        cf.generate(self.snapshot, self.dest, {"reclass"})
        self.assertFalse(list(self.dest.glob("*.docx")))
