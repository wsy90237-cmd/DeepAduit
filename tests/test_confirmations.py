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

    def test_party_alert_links_without_changing_balances(self):
        alert = dict(parties=["甲", "乙"], kind="客商不符", date="2024-02-01",
                     voucher="收-3", evidence="摘要冲突", next_step="复核回单")
        cf.generate(self.snapshot, self.dest, {"trade", "reclass"}, party_alerts=[alert])
        wb = load_workbook(self.dest / "生成清单.xlsx")
        self.addCleanup(wb.close)
        rows = list(wb["往来风险复核"].values)[1:]
        self.assertEqual(len(rows), 2)
        for name, filename, index, *_ in rows:
            self.assertTrue((self.dest / filename).is_file())
            self.assertEqual(wb["重分类建议"][f"A{index}"].value, name)

    def test_bank_number_preserves_leading_zeroes(self):
        from dataclasses import replace
        data = cf.dxn.read_paper_data(None, ("1002",))
        items = [replace(data.auxiliary[0], name="银行账号:甲银行 00000998 / 项目:一", ending=Decimal(6)),
                 replace(data.auxiliary[0], name="银行账号:甲银行 00000998 / 项目:二", ending=Decimal(6))]
        facts = cf.paper_sheets.facts(data.rows, auxiliary=items, checks=data.auxiliary_checks)
        self.assertEqual(facts["bank_accounts"], [dict(name="甲银行", account="甲银行 00000998",
                                                     number="00000998", balance=12)])
        other = LedgerRow("1012", "其他货币资金", ending=Decimal(12))
        self.assertFalse(cf.paper_sheets.facts([other])["bank_accounts"])

    def test_reclassification_only(self):
        cf.generate(self.snapshot, self.dest, {"reclass"})
        self.assertFalse(list(self.dest.glob("*.docx")))

    def test_valid_zip_with_wrong_direction_is_not_delivered(self):
        write = cf._letter

        def swapped(path, subject, cutoff, name, bank, balances):
            write(path, subject, cutoff, name, bank,
                  [(a, "贷" if d == "借" else "借", v) for a, d, v in balances])

        with patch.object(cf, "_letter", swapped), self.assertRaisesRegex(ValueError, "正文"):
            cf.generate(self.snapshot, self.dest, {"trade"})
        self.assertFalse(self.dest.exists())

    def test_wrong_reclassification_is_not_delivered(self):
        append = cf._append

        def wrong_amount(sheet, values):
            if sheet.title == "重分类建议" and isinstance(values[5], Decimal):
                values[5] += 1
            append(sheet, values)

        with patch.object(cf, "_append", wrong_amount), self.assertRaisesRegex(ValueError, "重分类建议"):
            cf.generate(self.snapshot, self.dest, {"reclass"})
        self.assertFalse(self.dest.exists())
