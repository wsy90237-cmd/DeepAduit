"""K 阶段：单张订单表的收款统计（合成数据 + 只读本地计算，不联网）。"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from openpyxl import Workbook

from tb_autofill import order_stats


def make_table(path, rows, headers=("日期", "订单号", "类型", "金额", "状态"), sheet="订单"):
    book = Workbook()
    ws = book.active
    ws.title = sheet
    ws.append(list(headers))
    for row in rows:
        ws.append(list(row))
    book.save(path)
    return path


def base_rows():
    return [
        (date(2026, 12, 30), "A", "商品", 100, "已付"),
        (date(2026, 12, 30), "B", "商品", 60, "已付"),
        (date(2026, 12, 30), "C", "退款", 20, "已退"),
        (date(2026, 12, 30), "D", "配送费", 8, "已付"),
        (date(2026, 12, 30), "E", "商品", 50, "未付"),
        (date(2026, 12, 29), "F", "商品", 200, "已付"),
    ]


class OrderStatsTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def table(self, rows, name="orders.xlsx", **kw):
        return make_table(self.root / name, rows, **kw)

    def mapping(self, path, sheet="订单"):
        info = order_stats.detect(path)
        found = next(s for s in info["sheets"] if s["name"] == sheet)
        return found["mapping"], found

    def test_pending_and_unpaid_do_not_inflate_receipts(self):
        day = date(2031, 1, 1)
        path = self.table([(day, "A", "配送费", 9, "未付"),
                           (day, "B", "商品", 40, "未完成"),
                           (day, "C", "退款", 8, "退款中"),
                           (day, None, "商品", 15, "已付"),
                           (None, "D", "商品", 5, "已付"),
                           (day, "E", "商品", 12, "已付"),
                           (day, "E", "商品", "=12", "已付")])
        result = order_stats.compute(path, "订单", self.mapping(path)[0], day)
        self.assertEqual(result["net"], 0)
        self.assertEqual(result["unpaid"], 9)
        self.assertEqual(len(result["pending"]), 6)
        self.assertIn("2031-01-01", result["summary"])

    def test_amount_aliases_must_not_hide_ambiguity(self):
        self.assertIsNone(order_stats._find_column(["金额", "实际金额"], "amount")[0])

    def test_detect_maps_five_roles_uniquely(self):
        path = self.table(base_rows())
        mapping, found = self.mapping(path)
        self.assertEqual(mapping, {"date": "日期", "order": "订单号", "kind": "类型",
                                   "amount": "金额", "status": "状态"})
        self.assertEqual(found["candidates"], {})

    def test_two_amount_columns_need_choice_not_guess(self):
        path = self.table([(date(2026, 12, 30), "A", "商品", 100, 100, "已付")],
                          headers=("日期", "订单号", "类型", "应收金额", "实付金额", "状态"))
        mapping, found = self.mapping(path)
        self.assertNotIn("amount", mapping)
        self.assertEqual(len(found["candidates"]["amount"]), 2)
        self.assertIn("实付金额", found["candidates"]["amount"])
        self.assertIn("应收金额", found["candidates"]["amount"])

    def test_today_receipts_148_and_excluding_delivery_140(self):
        path = self.table(base_rows())
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertEqual(result["net"], Decimal("148"))
        self.assertEqual(result["paid"], Decimal("160"))
        self.assertEqual(result["refund"], Decimal("20"))
        self.assertEqual(result["delivery"], Decimal("8"))
        self.assertEqual(result["unpaid"], Decimal("50"))
        self.assertEqual(result["summary"],
                         "今天净收 148 元，已扣退款 20 元，含配送费 8 元。还有 50 元未付。")
        self.assertTrue(result["complete"])
        self.assertIn("收款统计", result["note"])
        self.assertNotIn("利润", result["summary"])
        self.assertEqual(sorted(r["row"] for r in result["included"]), [2, 3, 4, 5, 6])
        self.assertNotIn(7, [r["row"] for r in result["included"]])

        excluded = order_stats.compute(path, "订单", mapping, date(2026, 12, 30), exclude={"delivery"})
        self.assertEqual(excluded["net"], Decimal("140"))
        self.assertEqual(result["net"] - excluded["net"], Decimal("8"))
        self.assertEqual([r["row"] for r in excluded["excluded"]], [5])

    def test_cross_midnight_and_same_amount_different_orders(self):
        rows = [(datetime(2026, 12, 30, 23, 59), "A1", "商品", 50, "已付"),
                (datetime(2026, 12, 31, 0, 1), "A2", "商品", 50, "已付"),
                (date(2026, 12, 30), "A3", "商品", 50, "已付")]
        path = self.table(rows)
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertEqual(result["net"], Decimal("100"))
        self.assertTrue(result["complete"])
        self.assertEqual([r["order"] for r in result["included"]], ["A1", "A3"])

    def test_duplicate_order_flagged_not_counted(self):
        rows = [(date(2026, 12, 30), "A", "商品", 100, "已付"),
                (date(2026, 12, 30), "A", "商品", 100, "已付"),
                (date(2026, 12, 30), "B", "商品", 60, "已付")]
        path = self.table(rows)
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertFalse(result["complete"])
        self.assertEqual(result["net"], Decimal("60"))
        self.assertEqual(len(result["pending"]), 2)
        self.assertIn("待核", result["summary"])

    def test_negative_refund_ambiguous_is_pending(self):
        rows = [(date(2026, 12, 30), "A", "商品", 100, "已付"),
                (date(2026, 12, 30), "C", "退款", -20, "已退")]
        path = self.table(rows)
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertFalse(result["complete"])
        self.assertEqual(result["net"], Decimal("100"))
        self.assertIn("方向不明", result["pending"][0]["pending"])

    def test_empty_formula_and_mixed_currency(self):
        rows = [(date(2026, 12, 30), "A", "商品", 100, "已付"),
                (date(2026, 12, 30), "B", "商品", None, "已付"),
                (date(2026, 12, 30), "C", "商品", "=100+20", "已付")]
        path = self.table(rows)
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertFalse(result["complete"])
        self.assertEqual(result["net"], Decimal("100"))
        self.assertEqual(len(result["pending"]), 2)

        book = Workbook()
        ws = book.active
        ws.title = "订单"
        ws.append(["日期", "订单号", "类型", "金额", "状态", "币种"])
        ws.append([date(2026, 12, 30), "A", "商品", 100, "已付", "CNY"])
        ws.append([date(2026, 12, 30), "B", "商品", 10, "已付", "USD"])
        mixed = self.root / "mixed.xlsx"
        book.save(mixed)
        info = order_stats.detect(mixed)
        mapping = info["sheets"][0]["mapping"]
        self.assertEqual(mapping.get("currency"), "币种")
        result = order_stats.compute(mixed, "订单", mapping, date(2026, 12, 30))
        self.assertTrue(result["mixed_currency"])
        self.assertIsNone(result["net"])
        self.assertFalse(result["complete"])
        self.assertIn("多种币种", result["summary"])

    def test_decimals_and_leading_zero_order(self):
        rows = [(date(2026, 12, 30), "0012", "商品", "12.50", "已付"),
                (date(2026, 12, 30), "0013", "配送费", 3.25, "已付"),
                (date(2026, 12, 30), "0014", "退款", 2.5, "已退")]
        path = self.table(rows)
        mapping, _ = self.mapping(path)
        result = order_stats.compute(path, "订单", mapping, date(2026, 12, 30))
        self.assertEqual(result["net"], Decimal("13.25"))
        self.assertEqual([r["order"] for r in result["included"]], ["0012", "0013", "0014"])

    def test_business_day_words_and_dates(self):
        self.assertEqual(order_stats.business_day("帮我看看今天卖了多少")[0], date(2026, 12, 30))
        self.assertEqual(order_stats.business_day("看看昨天的单")[0], date(2026, 12, 29))
        self.assertEqual(order_stats.business_day("明天卖了多少")[0], date(2026, 12, 31))
        self.assertEqual(order_stats.business_day("12月29日的")[0], date(2026, 12, 29))

    def test_missing_column_is_reported_not_guessed(self):
        path = self.table([(date(2026, 12, 30), "A", 100, "已付")],
                          headers=("日期", "订单号", "金额", "状态"))
        mapping, found = self.mapping(path)
        self.assertNotIn("kind", mapping)
        self.assertIn("kind", order_stats.ROLES)


if __name__ == "__main__":
    unittest.main()
