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

    def collect(self, rows, auxiliary):
        checks = tuple(dict(account_code=v.account_code, type_code=v.type_code, status="matched")
                       for v in auxiliary)
        return cf._collect(PaperData(rows=rows, auxiliary=auxiliary, auxiliary_checks=checks),
                           [r for r in rows if r.level == 1], True)

    def test_parent_dimension_used_once_when_children_are_business_lines(self):
        root = LedgerRow("1122", "应收账款", "应收账款", ending=Decimal(-10))
        leaves = [LedgerRow("112201", "服务", "应收账款/服务", level=2, ending=Decimal(-12)),
                  LedgerRow("112202", "商品", "应收账款/商品", level=2, ending=Decimal(2))]
        party = AuxiliaryBalanceRow("1122", root.name, "kh", "客户", "01", "甲", ending=root.ending)
        groups, missing = self.collect([root, *leaves], [party])
        self.assertEqual(list(groups.values()), [[party]])
        self.assertEqual(missing, [])
        children = [replace(party, account_code=r.code, ending=r.ending) for r in leaves]
        groups, missing = self.collect([root, *leaves], [party, *children])
        self.assertEqual(list(groups.values()), [children])
        self.assertEqual(missing, [])

    def test_distinct_dimensions_with_identical_code_and_name_not_netted(self):
        root = LedgerRow("1122", "应收账款", "应收账款", ending=Decimal(-10))
        leaves = [LedgerRow("112201", "服务", "应收账款/服务", level=2, ending=Decimal(-12)),
                  LedgerRow("112202", "商品", "应收账款/商品", level=2, ending=Decimal(2))]
        aux = [AuxiliaryBalanceRow(r.code, r.name, dim, label, "01", "甲", ending=r.ending)
               for r, dim, label in zip(leaves, ("kh", "wl"), ("客户", "往来单位"))]
        groups, missing = self.collect([root, *leaves], aux)
        self.assertEqual(len(groups), 2)
        self.assertEqual(missing, [])

    def test_auxiliary_does_not_override_unbalanced_parent(self):
        root = LedgerRow("1122", "应收账款", "应收账款", ending=Decimal(-10))
        leaf = LedgerRow("112201", "服务", "应收账款/服务", level=2, ending=Decimal(-12))
        party = AuxiliaryBalanceRow(leaf.code, leaf.name, "kh", "客户", "01", "甲", ending=leaf.ending)
        groups, missing = self.collect([root, leaf], [party])
        self.assertFalse(groups)
        self.assertIn("未核平", missing[0][-1])

    def test_bank_account_in_combined_excel_dimension(self):
        item = AuxiliaryBalanceRow("1002", "银行存款", "excel", "核算项目", "9", "项目:甲 / 银行账户:合成银行01")
        self.assertEqual(cf._party(item, True), "银行账户:合成银行01")
        self.assertEqual(cf._party(replace(item, name="银行账号:1 / 银行账号:2"), True), "")

    def test_unrelated_root_with_same_prefix_does_not_join_trade(self):
        unrelated = LedgerRow("11229", "其他资产", "其他资产", ending=Decimal(8))
        self.snapshot.rows.append(unrelated)
        data = replace(self.data, rows=tuple(self.snapshot.rows))
        folder, _, _ = cf.generate(self.snapshot, self.dest, {"reclass"}, data=data)
        wb = load_workbook(folder / "生成清单.xlsx")
        self.addCleanup(wb.close)
        self.assertEqual(wb["重分类建议"]["F2"].value, 16)
        self.assertEqual(wb["待核"].max_row, 2)

    def test_parent_ambiguity_cannot_be_bypassed_by_fallback_name(self):
        root = LedgerRow("1122", "应收账款", "应收账款", ending=Decimal(-10))
        leaf = LedgerRow("112201", "合成有限公司", "应收账款/合成有限公司", level=2, ending=Decimal(-10))
        data = PaperData(rows=(root, leaf), auxiliary_checks=(
            dict(account_code="1122", type_code="", status="ambiguous"),))
        groups, pending = cf._collect(data, [root], True)
        self.assertFalse(groups)
        self.assertEqual(len(pending), 1)

    def test_reclass_summary_tracks_grouped_amounts_only(self):
        rows = self.snapshot.rows
        rows[3] = replace(rows[3], ending=Decimal("-1216.40"))
        rows[6] = replace(rows[6], name="乙方有限公司", path="应收账款/乙方有限公司", ending=Decimal("-1200.40"))
        data = replace(self.data, rows=tuple(rows))
        _, _, pending = cf.generate(self.snapshot, self.dest, {"reclass"}, data=data)
        self.assertIn("重分类建议 2 条，借贷各计 1,216.40 元", pending[-1])
        self.assertIn("乙方有限公司，1,200.40 元", pending[-1])
