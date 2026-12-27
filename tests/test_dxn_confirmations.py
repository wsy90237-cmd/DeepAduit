"""Only synthetic ledger values are used here."""
from dataclasses import replace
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


class DxnConfirmationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dest = Path(tmp.name) / "draft"
        self.subject = Subject("1", "合成公司", 2024, 2, tmp.name)
        rows = []
        for code, root, amounts in [
                ("1002", "银行存款", [("甲银行", 10), ("甲银行", 1)]),
                ("1122", "应收账款", [("甲方有限公司", -20), ("甲方有限公司", 4), ("其他单位", -7)]),
                ("1601", "固定资产", [("机器", 11)])]:
            rows.append(LedgerRow(code, root, root, ending=Decimal(sum(x[1] for x in amounts))))
            for i, (name, value) in enumerate(amounts):
                rows.append(LedgerRow(f"{code}{i}", name, root + "/" + name, ending=Decimal(value), level=2))
        self.snapshot = SimpleNamespace(subject=self.subject, rows=rows, install_path="")
        self.data = PaperData(rows=tuple(rows), source_path=str(Path(tmp.name) / "data"))
        validate = patch.object(cf.dxn, "validate_paper_data_source", return_value=True)
        self.addCleanup(validate.stop)
        self.verify = validate.start()

    @patch.object(cf.dxn, "read_paper_data", side_effect=AssertionError("unexpected reread"))
    def test_scoped_reuse_leaves_and_reclass(self, read):
        folder, n, _ = cf.generate(self.snapshot, self.dest, {"trade", "bank", "reclass"}, data=self.data)
        self.assertEqual(n, 4)
        wb = load_workbook(folder / "生成清单.xlsx")
        self.addCleanup(wb.close)
        self.assertEqual([r[2:6] for r in list(wb["重分类建议"].values)[1:]],
                         [(-16, "应收账款", "预收账款", 16)])
        self.assertEqual(wb["待核"].max_row, 2)
        self.assertEqual(wb["来源明细"].max_row, 5)
        self.assertEqual(len(list(folder.glob("*银行*.docx"))), 2)
        for path in folder.glob("*.docx"):
            self.assertIn("末级科目待核", Document(path).paragraphs[2].text)

    def test_ambiguous_auxiliary_not_replaced_by_leaf(self):
        data = replace(self.data, auxiliary_checks=(
            {"account_code": "11220", "type_code": "", "status": "ambiguous"},))
        folder, _, _ = cf.generate(self.snapshot, self.dest, {"reclass"}, data=data)
        wb = load_workbook(folder / "生成清单.xlsx")
        self.addCleanup(wb.close)
        self.assertEqual(wb["重分类建议"].max_row, 1)
        self.assertEqual(wb["待核"].max_row, 3)

    def test_unreconciled_leaves_remain_pending(self):
        self.snapshot.rows[0] = replace(self.data.rows[0], ending=Decimal(13))
        data = replace(self.data, rows=tuple(self.snapshot.rows))
        folder, n, _ = cf.generate(self.snapshot, self.dest, {"bank"}, data=data)
        self.assertEqual(n, 0)
        wb = load_workbook(folder / "生成清单.xlsx")
        self.addCleanup(wb.close)
        self.assertIn("未核平", wb["待核"]["D2"].value)

    def test_reject_stale_project_and_period(self):
        aux = AuxiliaryBalanceRow("11220", "甲方有限公司", "01", "客户", "1", "甲", year=2023)
        for stale in (replace(self.data, source_path="other"), replace(self.data, auxiliary=(aux,))):
            with self.assertRaisesRegex(ValueError, "不一致"):
                cf.generate(self.snapshot, self.dest, {"trade"}, data=stale)
        self.verify.return_value = False
        with self.assertRaisesRegex(ValueError, "来源"):
            cf.generate(self.snapshot, self.dest, {"bank"}, data=self.data)
        self.assertFalse(self.dest.exists())
