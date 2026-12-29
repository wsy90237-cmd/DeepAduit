"""E/F/G 界面：多表/隐藏表/表头预览/列选择，两表对账、差异追溯与导出。"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

import tkinter as tk
from openpyxl import Workbook

from tb_autofill import reconcile_ui, theme


def make_book(path, sheets):
    book = Workbook()
    first = True
    for title, rows, options in sheets:
        ws = book.active if first else book.create_sheet()
        first = False
        ws.title = title
        for row in rows:
            ws.append(list(row))
        if options.get("hidden"):
            ws.sheet_state = "hidden"
    book.save(path)
    book.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class ReconcileUiTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        theme.install(root)
        root.withdraw()
        self.root = root
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name).resolve()
        self.left = self.dir / "左表.xlsx"
        self.right = self.dir / "右表.xlsx"
        make_book(self.left, [("Sheet", [("键", "金额"), ("A", 100), ("B", 50), ("C", 20)], {})])
        make_book(self.right, [("Sheet", [("键", "金额"), ("A", 100), ("B", 45), ("D", 8)], {})])
        self.dialog = reconcile_ui.ReconcileDialog(root)
        self.addCleanup(self.dialog.destroy)

    def prepare(self):
        dlg = self.dialog
        self.assertIsNotNone(dlg.load("left", self.left))
        self.assertIsNotNone(dlg.load("right", self.right))
        # 不静默猜测列
        self.assertEqual(dlg.state["left"]["key"], "")
        self.assertEqual(dlg.state["left"]["amount"], "")
        dlg.set_columns("left", "键", "金额")
        dlg.set_columns("right", "键", "金额")

    def test_changed_selection_invalidates_export_and_resume_requires_reselection(self):
        from types import SimpleNamespace
        from tb_autofill import agent_ui, tasks
        self.root.store = SimpleNamespace(path=self.dir / "settings")
        self.root.busy = self.root.agent_running = False
        self.prepare()
        self.dialog.run_reconcile()
        record = tasks.latest(self.root.store)
        self.assertEqual(record["state"], "needs_check")
        self.assertNotIn(self.left.name, str(record))
        self.dialog.load("left", self.right)
        self.assertIsNone(self.dialog.export_to(self.dir))
        agent_ui._continue_task(self.root, record)
        fresh = self.root.resume_reconcile
        self.assertIsNone(fresh.state["left"]["path"])
        self.assertIsNone(fresh.result)
        fresh.load("left", self.right)
        self.assertIn("旧结果已失效", fresh.status.cget("text"))
        agent_ui._continue_task(self.root, record)
        self.assertIs(self.root.resume_reconcile, fresh)

    def test_reconcile_categories_trace_and_export(self):
        dlg = self.dialog
        self.prepare()
        before_left, before_right = digest(self.left), digest(self.right)
        result = dlg.run_reconcile()
        self.assertIsNotNone(result)
        counts = result["counts"]
        self.assertEqual((counts["matched"], counts["amount_diff"], counts["left_only"], counts["right_only"]),
                         (1, 1, 1, 1))
        self.assertEqual((result["left_total"], result["right_total"], result["difference"]), (170, 153, 17))
        self.assertIn("相符 1", dlg.summary.cget("text"))
        self.assertEqual(dlg.filter("amount_diff"), 1)
        row = next(item for item in dlg.entries if item["category"] == "amount_diff")
        detail = dlg.describe(row)
        self.assertIn("左表第 3 行", detail)
        self.assertIn("右表第 3 行", detail)
        self.assertIn("50 - 45 = 5", detail)
        self.assertIn("不判断为错账", dlg.status.cget("text"))
        self.assertEqual(dlg.filter("matched"), 1)
        self.assertEqual(dlg.filter(), 4)

        out_dir = self.dir / "导出"
        out_dir.mkdir()
        info = dlg.export_to(out_dir)
        self.assertIsNotNone(info)
        self.assertTrue(info["verified"])
        self.assertTrue(Path(info["path"]).is_file())
        self.assertIn("已导出并回读核对", dlg.status.cget("text"))
        # 冲突不覆盖
        second = dlg.export_to(out_dir)
        self.assertIsNone(second)
        self.assertIn("未覆盖", dlg.status.cget("text"))
        self.assertEqual(digest(self.left), before_left)
        self.assertEqual(digest(self.right), before_right)

    def test_source_change_blocks_reconcile_and_export(self):
        dlg = self.dialog
        self.prepare()
        self.assertIsNotNone(dlg.run_reconcile())
        out_dir = self.dir / "out"
        out_dir.mkdir()
        with self.left.open("ab") as stream:
            stream.write(b"\0")
        self.assertIsNone(dlg.run_reconcile())
        self.assertIn("源文件已变化", dlg.status.cget("text"))
        self.assertIsNone(dlg.export_to(out_dir))
        self.assertEqual(list(out_dir.iterdir()), [])

    def test_hidden_sheet_second_header_and_duplicate_columns(self):
        book = self.dir / "复杂.xlsx"
        make_book(book, [
            ("汇总", [("键", "金额"), ("A", 1)], {}),
            ("明细", [("年度汇总表", None, None), ("键", "金额", "金额"), ("A", 100, 200)], {}),
            ("隐藏表", [("键", "金额"), ("X", 9)], {"hidden": True}),
        ])
        dlg = self.dialog
        info = dlg.load("left", book)
        self.assertIsNotNone(info)
        values = list(dlg.state["left"]["sheet_box"].cget("values"))
        self.assertTrue(any("隐藏表（隐藏）" in item for item in values))
        self.assertIn("包含隐藏表", dlg.state["left"]["sheet_info"].cget("text"))
        self.assertIn("表头含重复列名", dlg.state["left"]["sheet_info"].cget("text"))
        # 切到“明细”：建议第二行表头并展示预览
        dlg.state["left"]["sheet_box"].set("明细")
        dlg._sheet_changed("left")
        self.assertEqual(dlg.state["left"]["sheet"], "明细")
        self.assertEqual(list(dlg.state["left"]["head_box"].cget("values")), ["第 1 行", "第 2 行"])
        self.assertEqual(dlg.state["left"]["head_box"].get(), "第 2 行")
        self.assertIn("年度汇总表", dlg.state["left"]["preview"].cget("text"))
        # 重复列名不能按名称选择
        dlg.load("right", self.right)
        dlg.set_columns("left", "键", "金额")
        dlg.set_columns("right", "键", "金额")
        self.assertIsNone(dlg.run_reconcile())
        self.assertIn("重复列名", dlg.status.cget("text"))

    def test_missing_columns_or_same_column_rejected(self):
        dlg = self.dialog
        self.assertIsNotNone(dlg.load("left", self.left))
        self.assertIsNotNone(dlg.load("right", self.right))
        self.assertIsNone(dlg.run_reconcile())
        self.assertIn("请明确选择", dlg.status.cget("text"))
        dlg.set_columns("left", "键", "键")
        dlg.set_columns("right", "键", "金额")
        self.assertIsNone(dlg.run_reconcile())
        self.assertIn("不能相同", dlg.status.cget("text"))


if __name__ == "__main__":
    unittest.main()
