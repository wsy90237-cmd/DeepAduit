"""V2-L 界面：重启后显示上次算到哪与「接着办」，指纹变化不沿用旧结论，双击不重复。"""

from __future__ import annotations

from datetime import date
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk
from openpyxl import Workbook

from tb_autofill import agent_ui, order_flow, tasks


def build_book(path, rows):
    book = Workbook()
    ws = book.active
    ws.title = "订单"
    ws.append(["日期", "订单号", "类型", "金额", "状态"])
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


class TaskUiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(
            path=self.root / "settings.json",
            data={"ai_enabled": True, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
            has_key=True, get_key=lambda endpoint="": "sk-test")

    def open_app(self, destroy=True):
        app = tk.Tk()
        if destroy:
            def _close(a=app):
                try:
                    a.destroy()
                except tk.TclError:
                    pass
            self.addCleanup(_close)
        app.geometry("980x680+0+0")
        app.pages = {"agent": tk.Frame(app)}
        app.pages["agent"].pack(fill="both", expand=True)
        app.loaded_subject = app.scan = None
        app.rows = []
        app.busy = False
        app.toggle_sidebar = lambda: None
        app._open_tb_review = lambda: None
        with patch.object(agent_ui, "refresh"):
            agent_ui.build(app)
        app.store = self.store
        app.update()
        return app

    def test_restart_shows_summary_time_and_continue(self):
        app = self.open_app()
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app.office_attachment = book
        app.office_root = book.parent
        order_flow.after_select(app)
        app.agent_input.insert("1.0", "帮我看看今天卖了多少")
        agent_ui._send(app)
        app.update()
        saved = tasks.latest(self.store)
        self.assertIn("今天净收 148", saved["summary"])
        self.assertIn("updated", saved)
        app.destroy()

        app2 = self.open_app()
        agent_ui._task_strip(app2)
        self.assertTrue(hasattr(app2, "pending_task_btn"))
        self.assertEqual(app2.pending_task_btn.cget("text"), "接着办")
        self.assertIn("今天净收 148", app2.pending_task_summary.cget("text"))
        # 点击接着办：必须重新选表；取消则不算、不沿用旧结论
        with patch.object(order_flow.workspace_tools, "select_file", return_value=None):
            app2.pending_task_btn.invoke()
        app2.update()
        self.assertFalse(hasattr(app2, "order_result"))
        # 重新选同一张表 → 指纹一致 → 按当前文件重算
        with patch.object(order_flow.workspace_tools, "select_file", return_value=book):
            app2.pending_task_btn.invoke()
        app2.update()
        self.assertEqual(app2.order_result["net"], 148)
        self.assertNotIn("旧结论", app2.agent_chat.get("1.0", "end"))

    def test_changed_file_warns_and_recomputes(self):
        app = self.open_app()
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app.office_attachment = book
        app.office_root = book.parent
        order_flow.after_select(app)
        app.agent_input.insert("1.0", "帮我看看今天卖了多少")
        agent_ui._send(app)
        app.update()
        app.destroy()

        changed = build_book(book, base_rows()[:3])  # 去掉配送费与未付、昨日行
        app2 = self.open_app()
        agent_ui._task_strip(app2)
        with patch.object(order_flow.workspace_tools, "select_file", return_value=changed):
            app2.pending_task_btn.invoke()
        app2.update()
        text = app2.agent_chat.get("1.0", "end")
        self.assertIn("指纹已变化", text)
        self.assertIn("旧结论不再适用", text)
        self.assertEqual(app2.order_result["net"], 140)
        from tb_autofill import tasks
        self.assertEqual(tasks.check(tasks.latest(app2.store), changed), "same")

    def test_double_click_continues_once(self):
        app = self.open_app()
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app.office_attachment = book
        app.office_root = book.parent
        order_flow.after_select(app)
        app.agent_input.insert("1.0", "帮我看看今天卖了多少")
        agent_ui._send(app)
        app.update()
        before = tasks.latest(self.store)["item_id"]
        app.destroy()

        app2 = self.open_app()
        agent_ui._task_strip(app2)
        calls = []
        original = order_flow.handle_message

        def counting(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)

        count_all = counting

        original_select = order_flow.workspace_tools.select_file

        def slow_select(*args, **kwargs):
            # 模拟文件对话框开着时用户又双击了「接着办」
            if not calls:
                app2.pending_task_btn.invoke()
            return book

        with patch.object(order_flow.workspace_tools, "select_file", side_effect=slow_select), \
                patch.object(order_flow, "handle_message", side_effect=counting):
            app2.pending_task_btn.invoke()
        app2.update()
        self.assertEqual(len(calls), 1)
        self.assertEqual(tasks.latest(self.store)["item_id"], before)
        self.assertEqual(sum("今天净收" in c.summary for c in app2.order_cards), 1)
        # 完成后再次点击可以正常重算（不是永久锁死）
        with patch.object(order_flow.workspace_tools, "select_file", return_value=book), \
                patch.object(order_flow, "handle_message", side_effect=count_all):
            app2.pending_task_btn.invoke()
        app2.update()
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
