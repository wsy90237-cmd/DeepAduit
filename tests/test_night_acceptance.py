"""J 阶段独立综合验收：另一组未参与开发的合成数据，串起选表、汇总、对账、追溯、导出与重启找回。"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from decimal import Decimal
from pathlib import Path

import tkinter as tk
from openpyxl import Workbook

from tb_autofill import ai, memory_store, reconcile_ui, theme, workspace_tools
from tb_autofill.permissions import Permissions


def make_book(path, sheets):
    book = Workbook()
    first = True
    for title, rows in sheets:
        ws = book.active if first else book.create_sheet()
        first = False
        ws.title = title
        for row in rows:
            ws.append(list(row))
    book.save(path)
    book.close()


class NightAcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_full_flow_with_fresh_synthetic_data(self):
        # 1) 单文件按月汇总：4 个月、含负数与小数，独立计算期望值
        summary_book = self.root / "季度流水.xlsx"
        rows = [("1月", 120.50), ("1月", -20.25), ("2月", 300.00), ("3月", 45.75),
                ("3月", -5.75), ("4月", 80.00), ("4月", 0.00)]
        make_book(summary_book, [("流水", [("月份", "金额")] + rows)])
        expected = {}
        for month, amount in rows:
            expected[month] = expected.get(month, Decimal(0)) + Decimal(str(amount))
        info = {}
        out, name = workspace_tools.summarize(
            self.root, summary_book.name,
            json.dumps({"group": "月份", "amount": "金额", "output": "季度汇总.xlsx"}, ensure_ascii=False),
            Permissions(), "按月汇总生成季度汇总.xlsx", threading.Event(), info=info)
        self.assertEqual(name, "季度汇总.xlsx")
        self.assertEqual(dict(info["items"]), expected)
        self.assertEqual(info["total"], sum(expected.values()))
        self.assertTrue(info["verified"])
        self.assertTrue((self.root / "季度汇总.xlsx").is_file())
        self.assertEqual(info["max_groups"], ["2月"])
        self.assertEqual(info["min_groups"], ["3月"])
        self.assertEqual(info["gap"], expected["2月"] - expected["3月"])
        self.assertNotIn(str(self.root), info["summary"])

        # 2) 选表 + 对账 + 差异追溯 + 导出（真实 Tk 对话框，合成两表）
        left = self.root / "应收左.xlsx"
        right = self.root / "应收右.xlsx"
        make_book(left, [("汇总", [("应收对账表", None, None), ("单号", "应收金额", "备注"),
                                   ("K001", "120.50", "正常"), ("K002", "-30.25", "红字"),
                                   ("K003", "50.00", "仅左"), ("", "10.00", "缺键"),
                                   ("K005", "80.00", "重复一"), ("K005", "80.00", "重复二"),
                                   ("K006", "=1+2", "公式")])])
        make_book(right, [("汇总", [("应收对账表", None, None), ("单号", "应收金额", "备注"),
                                    ("K001", "120.50", "正常"), ("K002", "-30.00", "红字"),
                                    ("K007", "45.75", "仅右")])])
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        theme.install(root)
        root.withdraw()
        dlg = reconcile_ui.ReconcileDialog(root)
        self.addCleanup(dlg.destroy)
        self.assertIsNotNone(dlg.load("left", left))
        self.assertIsNotNone(dlg.load("right", right))
        self.assertEqual(dlg.state["left"]["head_box"].get(), "第 2 行")
        self.assertEqual(dlg.state["left"]["key"], "")
        dlg.set_columns("left", "单号", "应收金额")
        dlg.set_columns("right", "单号", "应收金额")
        result = dlg.run_reconcile()
        self.assertIsNotNone(result)
        counts = result["counts"]
        self.assertEqual(counts["matched"], 1)
        self.assertEqual(counts["amount_diff"], 1)
        self.assertEqual(counts["left_only"], 1)
        self.assertEqual(counts["right_only"], 1)
        self.assertEqual(counts["duplicate"], 1)
        self.assertEqual(counts["missing_key"], 1)
        self.assertEqual(counts["formula"], 1)
        self.assertEqual(result["left_total"], Decimal("310.25"))
        self.assertEqual(result["right_total"], Decimal("136.25"))
        self.assertEqual(result["difference"], Decimal("174.00"))
        diff_row = next(item for item in dlg.entries if item["category"] == "amount_diff")
        detail = dlg.describe(diff_row)
        self.assertIn("-30.25", detail)
        self.assertIn("-30.00", detail)
        self.assertIn("-0.25", detail)
        out_dir = self.root / "验收导出"
        out_dir.mkdir()
        export = dlg.export_to(out_dir)
        self.assertTrue(export["verified"])
        self.assertTrue(Path(export["path"]).is_file())
        self.assertIsNone(dlg.export_to(out_dir))

        # 3) 重启找回：新建 Archive 实例后仍能搜索、读到标题与置顶
        db_path = self.root / "conversation.sqlite3"
        archive = memory_store.Archive(db_path)
        archive.save("general", "fresh-1", "季度流水汇总怎么看", "先看最高月份与差额。")
        archive.save("general", "fresh-2", "同名对话", "另一条回复，含特殊字符 100%_ok")
        archive.rename("general", "fresh-1", "季度流水复盘")
        archive.pin("general", "fresh-1", True)
        reopened = memory_store.Archive(db_path)
        found = reopened.threads("general", "复盘")
        self.assertEqual([item["thread"] for item in found], ["fresh-1"])
        self.assertTrue(found[0]["pinned"])
        self.assertEqual([item["thread"] for item in reopened.threads("general", "100%_")], ["fresh-2"])
        self.assertEqual(reopened.search("general", "fresh-1"), [("季度流水汇总怎么看", "先看最高月份与差额。")])

        # 4) 真流式解析（另一组中文句子，按字节拆包）
        def chunk(text=None, finish=None):
            return "data: " + json.dumps({"choices": [{"delta": {"content": text} if text is not None else {},
                                                         "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"
        raw = (": ping\n\n" + chunk("综合验收：") + chunk("最高是2月，") + chunk("最低是4月。") +
               chunk("", finish="stop") + "data: [DONE]\n\n").encode("utf-8")
        pieces = [raw[i:i + 1] for i in range(len(raw))]
        seen = []
        client = ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=lambda p, b: pieces)
        reply = client.general_chat([{"role": "user", "content": "结论是什么"}], on_delta=seen.append)
        self.assertEqual(reply, "综合验收：最高是2月，最低是4月。")
        self.assertEqual("".join(seen), reply)


if __name__ == "__main__":
    unittest.main()
