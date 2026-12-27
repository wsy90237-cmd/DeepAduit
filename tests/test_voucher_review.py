from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from tb_autofill.models import JournalRow, JournalRows, LedgerRow, PaperData
from tb_autofill import voucher_review


ROWS = (LedgerRow("112201", "星源公司", "应收账款/星源公司", level=2),
        LedgerRow("112202", "宝林公司", "应收账款/宝林公司", level=2),
        LedgerRow("6602", "管理费用"), LedgerRow("1002", "银行存款"),
        LedgerRow("6001", "主营业务收入"))


def voucher(number, summary, debit="112201", credit="6001", month=12):
    line = JournalRow(month, f"2025-{month:02d}-30", f"记-{number}", "1", summary, debit, Decimal(150))
    return [line, replace(line, line="2", code=credit, debit=None, credit=Decimal(150))]


def findings(lines, complete=True):
    data = PaperData(journal=JournalRows(lines, complete=complete))
    return voucher_review.scan(data, ROWS, 2025)["findings"]


class VoucherReview(unittest.TestCase):
    def test_period_party_duplicate_and_gaps(self):
        lines = (voucher(1, "宝林公司销售") + voucher(2, "2026年1月交付") + voucher(3, "客户回款", "112201", "1002")
                 + voucher(5, "发票008372") + voucher(6, "发票008372"))
        result = findings(lines)
        self.assertEqual([i["kind"] for i in result], ["客商不符", "疑似跨期", "收付方向不符", "疑似重复入账", "凭证断号"])
        self.assertEqual(result[-1]["missing_numbers"], [4])
        self.assertEqual(result[-2]["related_voucher"], "记-5")
        self.assertEqual(result[0]["lines"], ["1", "2"])
        self.assertCountEqual(result[0]["parties"], ["星源公司", "宝林公司"])
        self.assertEqual([i["kind"] for i in findings(lines, False)], ["客商不符", "疑似跨期"])

    def test_recurring_and_escaping(self):
        lines = sum((voucher(1, "计提折旧<script>", "6602", "1002", m) for m in range(1, 13) if m != 9), [])
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            voucher_review.export(folder, PaperData(journal=JournalRows(lines)), ROWS, 2025)
            report = json.loads((folder / "异常线索.json").read_text(encoding="utf-8"))
            self.assertEqual([i["missing_month"] for i in report["findings"]], [9])
            self.assertNotIn("<script>", (folder / "异常线索.html").read_text(encoding="utf-8"))

    def test_ambiguous_and_routine_cases(self):
        self.assertFalse(findings(voucher(1, "星源公司销售") + voucher(2, "宝林公司代付", "1002", "112201")
                                  + voucher(3, "收2024年12月货款", "1002", "112201")
                                  + voucher(4, "冲回2024年12月暂估") + voucher(5, "2025年12月交付")))
        self.assertFalse(findings([]))

    def test_equipment_and_fixed_monthly_gaps(self):
        rows = sum((voucher(1, "办公房租", "6602", "1002", m) for m in range(1, 13) if m not in (3, 8)), [])
        self.assertEqual([f["missing_month"] for f in findings(rows)], [3, 8])
        self.assertFalse(findings(rows, False))
        rows[0] = replace(rows[0], debit=Decimal(120))
        self.assertFalse(findings(rows))
        for text, count in [("新购服务器 使用寿命5年", 1), ("购入设备维修配件 使用期3年", 0),
                            ("采购仪器 使用年限1年", 0)]:
            self.assertEqual(len(findings(voucher(1, text, "6602", "1002"))), count)

    def test_posting_outlier_needs_consistent_peer_group(self):
        lines = sum((voucher(i, f"银行手续费 回单{i}", "6602", "1002") for i in range(1, 10)), [])
        other = voucher(10, "银行手续费 回单10", "112201", "1002")
        self.assertFalse(findings(lines[:8] + other))
        result = findings(lines + other)
        self.assertEqual([i["kind"] for i in result], ["科目使用异常"])
        self.assertEqual(result[0]["voucher"], "记-10")
