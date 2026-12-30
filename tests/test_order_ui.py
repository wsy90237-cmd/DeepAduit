"""V2-K 界面：真实 Tk 下口语触发、结果卡、排除配送费、歧义点选与空表提示。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk

from openpyxl import Workbook

from tb_autofill import agent_ui, order_flow, order_stats


def build_book(path, rows, headers=("日期", "订单号", "类型", "金额", "状态"), sheet="订单"):
    book = Workbook()
    ws = book.active
    ws.title = sheet
    ws.append(list(headers))
    for row in rows:
        ws.append(list(row))
    book.save(path)
    return path


def rows():
    return [
        (date(2026, 12, 30), "A", "商品", 100, "已付"),
        (date(2026, 12, 30), "B", "商品", 60, "已付"),
        (date(2026, 12, 30), "C", "退款", 20, "已退"),
        (date(2026, 12, 30), "D", "配送费", 8, "已付"),
        (date(2026, 12, 30), "E", "商品", 50, "未付"),
        (date(2026, 12, 29), "F", "商品", 200, "已付"),
    ]


def chat_text(app):
    return app.agent_chat.get("1.0", "end")


class OrderUiTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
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
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(
            path=self.root / "settings.json",
            data={"ai_enabled": True, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
            has_key=True, get_key=lambda endpoint="": "sk-test")
        app.store = self.store
        app.update()
        self.app = app

    def pick(self, name="朝阳店订单.xlsx", table=None, **kw):
        path = build_book(self.root / name, table if table is not None else rows(), **kw)
        self.app.office_attachment = path
        self.app.office_root = path.parent
        order_flow.after_select(self.app)
        return path

    def say(self, text):
        self.app.agent_input.delete("1.0", "end")
        self.app.agent_input.insert("1.0", text)
        agent_ui._send(self.app)
        self.app.update()

    def test_colloquial_today_shows_148_and_excluding_delivery_140(self):
        self.pick()
        self.say("帮我看看今天卖了多少")
        self.assertIsNotNone(self.app.order_result)
        self.assertEqual(self.app.order_result["net"], Decimal("148"))
        self.assertEqual(self.app.order_result["summary"],
                         "今天净收 148 元，已扣退款 20 元，含配送费 8 元。还有 50 元未付。")
        self.assertEqual(self.app.order_card.summary, self.app.order_result["summary"])
        self.assertIn("收款统计", self.app.order_card.title_label.cget("text"))

        self.say("今天先别算配送费")
        self.assertEqual(self.app.order_result["net"], Decimal("140"))
        self.assertIn("148 → 140", chat_text(self.app))
        self.assertIn("少算配送费 8", chat_text(self.app))
        self.assertIn("已排除配送费", self.app.order_card.summary)
        self.assertNotIn("含配送费 0", self.app.order_card.summary)
        self.assertEqual(self.app.pending_task["summary"], self.app.order_card.summary)

    def test_local_followups_and_stale_card_do_not_trigger_model_or_reopen_file(self):
        from tb_autofill import routing
        self.pick()
        with patch.object(agent_ui.ai.DeepSeekClient, "from_store", side_effect=AssertionError) as model:
            self.say("昨天卖了多少")
            self.assertEqual(self.app.order_result["net"], 200)
            self.say("今天卖了多少")
            self.assertEqual(self.app.order_result["net"], 148)
            self.say("今天先别算配送费")
            self.assertEqual(self.app.order_result["net"], 140)
            self.app.office_attachment = None
            with patch.object(order_stats, "compute") as compute:
                self.app.order_card.undo_button.invoke()
                compute.assert_not_called()
            model.assert_not_called()
        self.assertEqual(routing.model_calls(self.store), 0)
        self.assertEqual([s["route"] for s in routing.steps(self.store)], ["local", "local", "rule"])

    def test_view_rows_and_copy(self):
        self.pick()
        self.say("算一下今天的订单")
        card = self.app.order_card
        card.rows_button.invoke()
        self.app.update()
        text = chat_text(self.app)
        self.assertIn("第 2 行", text)
        self.assertIn("第 5 行 · D · 配送费", text)
        self.assertIn("第 7 行", text)
        self.assertIn("第 4 行 · C · 退款", text)
        card.copy_button.invoke()
        self.assertIn("今天净收 148", self.app.clipboard_get())

    def test_two_amount_columns_ask_user_and_compute_after_choice(self):
        table = [
            (date(2026, 12, 30), "A", "商品", 999, 100, "已付"),
            (date(2026, 12, 30), "B", "商品", 999, 60, "已付"),
        ]
        self.pick("朝阳店订单.xlsx", table, headers=("日期", "订单号", "类型", "应收金额", "实付金额", "状态"))
        self.say("今天卖了多少")
        self.assertIsNone(self.app.order_result)
        self.assertTrue(hasattr(self.app, "order_pick"))
        self.app.order_pick.destroy()
        order_flow._run(self.app, "今天卖了多少",
                        mapping={"date": "日期", "order": "订单号", "kind": "类型",
                                 "amount": "实付金额", "status": "状态"},
                        sheet_name="订单")
        self.assertEqual(self.app.order_result["net"], Decimal("160"))

        self.say("这次不算配送费")
        self.assertEqual(self.app.order_result["net"], 160)
        self.assertEqual(self.app.order_mapping["amount"], "实付金额")

    def test_replacement_during_confirmation_cannot_save_rule(self):
        from tb_autofill import business_rules
        path = self.pick()
        self.say("今天卖了多少")

        def replace(*args, **kwargs):
            build_book(path, rows()[:1])
            return True
        with patch("tkinter.messagebox.askyesno", side_effect=replace):
            self.say("以后都不算配送费")
        self.assertIsNone(self.app.order_result)
        self.assertFalse(business_rules.path_for(self.store).exists())
        self.assertIn("已失效", chat_text(self.app))

    def test_order_scope_and_unclear_requests(self):
        path = self.pick()
        self.assertNotEqual(order_flow.scope_from_path(path),
                            order_flow.scope_from_path(path.parent / "other" / path.name))
        with patch.object(order_stats, "compute") as compute:
            for q in ("2026-02-29卖了多少", "不算配送费又要算配送费", "不算配送费和退款"):
                order_flow.handle_message(self.app, q)
            compute.assert_not_called()
        for q in ("怎么申请收款码", "帮我写收款通知"):
            self.assertFalse(order_flow.is_order_request(q))

    def test_feedback_undo_targets_one_answer(self):
        from tb_autofill import feedback
        for answer in ("第一段回答", "第二段回答"):
            agent_ui._append_message(self.app, "agent", answer)
        holders = [w for w in self.app.agent_chat.winfo_children() if hasattr(w, "feedback")]
        self.assertEqual(len(holders), 2)
        holders[0].feedback["send"]("not_useful", "太长")
        holders[1].feedback["send"]("useful")
        next(w for w in holders[0].winfo_children() if w.cget("text") == "撤销").invoke()
        items = feedback._load(feedback.path_for(self.store))["items"]
        self.assertEqual([i["undone"] for i in items], [True, False])
        self.assertEqual(items[0]["reason"], "太长")

    def test_local_reconcile_only_in_free_chat(self):
        self.assertTrue(agent_ui._local_reconciliation(self.app, "这两份哪里对不上？"))
        self.assertFalse(agent_ui._local_reconciliation(self.app, "写份两表对账说明"))
        self.pick()
        self.assertFalse(agent_ui._local_reconciliation(self.app, "这两份哪里对不上"))

    def test_missing_column_does_not_compute(self):
        self.pick("朝阳店订单.xlsx", [(date(2026, 12, 30), "A", 100, "已付")],
                  headers=("日期", "订单号", "金额", "状态"))
        self.say("今天卖了多少")
        self.assertIsNone(self.app.order_result)
        self.assertIn("还缺", chat_text(self.app))

    def test_order_question_without_file_is_not_intercepted(self):
        self.assertFalse(hasattr(self.app, "order_result"))
        self.assertTrue(order_flow.is_order_request("帮我看看今天卖了多少"))
        self.assertFalse(order_flow.is_order_request("帮我核对底稿余额"))
        self.assertFalse(order_flow.is_order_request("这两份哪里对不上"))

    def test_button_path_starts_from_fresh_file(self):
        path = build_book(self.root / "朝阳店订单.xlsx", rows())
        with patch.object(order_flow.workspace_tools, "select_file", return_value=path):
            self.app.office_attachment = path
            self.app.office_root = path.parent
            order_flow.start_from_button(self.app)
        self.app.update()
        self.assertEqual(self.app.order_result["net"], Decimal("148"))


if __name__ == "__main__":
    unittest.main()
