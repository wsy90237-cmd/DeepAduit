"""V2-M 规则：只改本次/限当天/以后先确认再保存、同店次日、不同店、反向覆盖、撤销、清空、原表不变。"""

from __future__ import annotations

from datetime import date
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from openpyxl import Workbook

from tb_autofill import business_rules, order_flow, tasks


def build_book(path, rows, headers=("日期", "订单号", "类型", "金额", "状态"), sheet="订单"):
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


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RuleParseTests(unittest.TestCase):
    def test_parse_modes(self):
        self.assertEqual(business_rules.parse("这次不算配送费")["mode"], "this")
        self.assertEqual(business_rules.parse("今天不算配送费")["mode"], "day")
        self.assertEqual(business_rules.parse("以后都不算配送费")["mode"], "always")
        self.assertEqual(business_rules.parse("这次要算配送费")["value"], True)
        self.assertIsNone(business_rules.parse("帮我看看今天卖了多少"))

    def test_only_restricted_fields_allowed(self):
        with self.assertRaises(ValueError):
            business_rules.add("unused.json", field="profit", scope="shop:朝阳店")
        self.assertEqual(business_rules.FIELDS, ("delivery", "refund"))


class RuleFlowTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(path=self.root / "settings.json")
        self.rules = business_rules.path_for(self.store)

    def _app(self, path, scope):
        app = SimpleNamespace(store=self.store, office_attachment=path, order_path=None, order_info=None,
                              order_scope=scope, order_result=None, order_exclude=set(),
                              order_instruction=None, order_day=None, order_last_day=None,
                              order_before=(None, None), order_stale=False, order_cards=[],
                              order_mapping=None, order_last_text="", agent_chat=None,
                              agent_input=None)
        order_flow.after_select(app)
        app.order_scope = scope  # 测试可直接指定店铺范围（文件名识别不到时）
        return app

    def _run(self, app, text, day=None, mapping=None, exclude=None):
        return order_flow._run(app, text, mapping=mapping, day=day, exclude=exclude)

    def test_this_time_only_then_next_day_back_to_long_rule(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app = self._app(book, "shop:朝阳店")
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 148)
        # 临时口令「这次不算配送费」只改本次
        self._run(app, "这次不算配送费")
        self.assertEqual(app.order_result["net"], 140)
        self.assertEqual(business_rules.rules(self.rules), [])
        # 下一问不带口令 → 回到 148
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 148)

    def test_day_scope_limited_to_business_day(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app = self._app(book, "shop:朝阳店")
        self._run(app, "今天不算配送费")
        self.assertEqual(app.order_result["net"], 140)
        self.assertEqual(business_rules.rules(self.rules), [])
        # 次日不带口令 → 不继承「今天不算」
        self._run(app, "明天卖了多少", day=date(2026, 12, 31))
        self.assertEqual(app.order_result["exclude"], [])
        # 隔天再问今天 → 仍然不算（当天限定）
        self._run(app, "今天卖了多少", day=date(2026, 12, 30))
        self.assertEqual(app.order_result["net"], 140)

    def test_always_requires_confirmation_and_only_same_shop(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app = self._app(book, "shop:朝阳店")
        with patch("tkinter.messagebox.askyesno", return_value=False):
            _, note = order_flow._apply_rules(app, "以后都不算配送费", "shop:朝阳店", date(2026, 12, 30))
        self.assertIn("未保存", note)
        self.assertEqual(business_rules.rules(self.rules), [])
        with patch("tkinter.messagebox.askyesno", return_value=True):
            _, note = order_flow._apply_rules(app, "以后都不算配送费", "shop:朝阳店", date(2026, 12, 30))
        self.assertIn("已保存长期规则", note)
        self.assertEqual(len(business_rules.rules(self.rules)), 1)
        self.assertEqual(business_rules.rules(self.rules)[0]["value"], False)
        # 本次立刻生效
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 140)
        # 次日同店仍生效
        next_day = [(date(2026, 12, 31), "G", "商品", 90, "已付"),
                    (date(2026, 12, 31), "H", "配送费", 6, "已付")]
        next_book = build_book(self.root / "朝阳店订单.xlsx", next_day)
        app_next = self._app(next_book, "shop:朝阳店")
        self._run(app_next, "明天卖了多少", day=date(2026, 12, 31))
        self.assertEqual(app_next.order_result["net"], 90)
        self.assertEqual(app_next.order_result["exclude"], ["delivery"])
        # 不同店同表头 → 不套用
        other = build_book(self.root / "新店订单.xlsx", next_day)
        app_other = self._app(other, "shop:新店")
        self._run(app_other, "明天卖了多少", day=date(2026, 12, 31))
        self.assertEqual(app_other.order_result["net"], 96)
        self.assertEqual(app_other.order_result["exclude"], [])

    def test_reverse_override_and_expiry(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        business_rules.add(self.rules, field="delivery", scope="shop:朝阳店", value=False)
        app = self._app(book, "shop:朝阳店")
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 140)
        # 反向临时覆盖：这次要算
        self._run(app, "这次要算配送费")
        self.assertEqual(app.order_result["net"], 148)
        # 下一次不带口令 → 回到长期规则
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 140)
        # 长期规则本身没被改
        self.assertFalse(business_rules.rules(self.rules)[0]["value"])

    def test_conflicting_instructions_last_wins(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app = self._app(book, "shop:朝阳店")
        self._run(app, "这次不算配送费")
        self.assertEqual(app.order_result["net"], 140)
        self._run(app, "这次要算配送费")
        self.assertEqual(app.order_result["net"], 148)

    def test_undo_restore_and_persist_across_restart(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        business_rules.add(self.rules, field="delivery", scope="shop:朝阳店", value=False)
        app = self._app(book, "shop:朝阳店")
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 140)
        # 临时反向覆盖后点「撤销」：回到本次之前的口径，长期规则仍生效
        self._run(app, "这次要算配送费")
        self.assertEqual(app.order_result["net"], 148)
        order_flow.undo(app)
        self.assertEqual(app.order_result["net"], 140)
        # 撤销长期规则本身，重启后仍生效
        business_rules.undo_last(self.rules)
        self.assertEqual(business_rules.rules(self.rules), [])
        app2 = self._app(book, "shop:朝阳店")
        self._run(app2, "今天卖了多少")
        self.assertEqual(app2.order_result["net"], 148)

    def test_forget_and_clear(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        business_rules.add(self.rules, field="delivery", scope="shop:朝阳店", value=False)
        business_rules.add(self.rules, field="refund", scope="shop:朝阳店", value=False)
        self.assertEqual(len(business_rules.rules(self.rules)), 2)
        with patch("tkinter.messagebox.askyesno", return_value=False):
            self.assertFalse(order_flow.forget(SimpleNamespace(store=self.store)))
        self.assertEqual(len(business_rules.rules(self.rules)), 2)
        with patch("tkinter.messagebox.askyesno", return_value=True):
            business_rules.add(self.rules, field="delivery", scope="shop:另一店", value=False)
            self.assertFalse(order_flow.forget(SimpleNamespace(store=self.store)))
            self.assertTrue(order_flow.forget(SimpleNamespace(store=self.store, order_scope="shop:朝阳店")))
        self.assertEqual([r["scope"] for r in business_rules.rules(self.rules)], ["shop:另一店"])
        business_rules.add(self.rules, field="delivery", scope="shop:朝阳店", value=False)
        business_rules.clear(self.rules)
        self.assertEqual(business_rules.rules(self.rules), [])

    def test_unknown_shop_only_this_time(self):
        book = build_book(self.root / "订单.xlsx", base_rows())
        app = self._app(book, None)
        self.assertIsNone(app.order_scope)
        with patch("tkinter.messagebox.askyesno", return_value=True) as ask:
            _, note = order_flow._apply_rules(app, "以后都不算配送费", None, date(2026, 12, 30))
        self.assertFalse(ask.called)  # 识别不到店铺时不给长期保存入口
        self.assertIn("只对本次生效", note)
        self.assertEqual(business_rules.rules(self.rules), [])
        self._run(app, "以后都不算配送费")
        self.assertEqual(app.order_result["net"], 140)
        self._run(app, "今天卖了多少")
        self.assertEqual(app.order_result["net"], 148)
        # 同一业务日的后续跟话也不被「以后」污染
        self._run(app, "那今天卖了多少")
        self.assertEqual(app.order_result["net"], 148)

    def test_original_file_unchanged(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        before = digest(book)
        app = self._app(book, "shop:朝阳店")
        self._run(app, "今天卖了多少")
        with patch("tkinter.messagebox.askyesno", return_value=True):
            order_flow._apply_rules(app, "以后都不算配送费", "shop:朝阳店", date(2026, 12, 30))
        self._run(app, "今天卖了多少")
        order_flow.undo(app)
        self.assertEqual(digest(book), before)


if __name__ == "__main__":
    unittest.main()


class RuleUiTests(unittest.TestCase):
    """真实 Tk：结果卡上的撤销/查看/忘记按钮、说明文字与重启后的长期规则。"""

    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        import tkinter as tk
        from tb_autofill import agent_ui
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(
            path=self.root / "settings.json",
            data={"ai_enabled": True, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
            has_key=True, get_key=lambda endpoint="": "sk-test")
        self.rules = business_rules.path_for(self.store)
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(lambda: self._close(app))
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
        self.app = app
        self.book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        app.office_attachment = self.book
        app.office_root = self.book.parent
        order_flow.after_select(app)

    @staticmethod
    def _close(app):
        try:
            app.destroy()
        except Exception:
            pass

    def say(self, text):
        from tb_autofill import agent_ui
        self.app.agent_input.delete("1.0", "end")
        self.app.agent_input.insert("1.0", text)
        agent_ui._send(self.app)
        self.app.update()

    def test_card_undo_view_forget_buttons(self):
        from tb_autofill import agent_ui
        self.say("帮我看看今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 148)
        with patch("tkinter.messagebox.askyesno", return_value=True):
            self.say("以后都不算配送费")
        self.assertEqual(self.app.order_result["net"], 140)
        self.assertEqual(len(business_rules.rules(self.rules)), 1)
        self.assertIn("已保存长期规则", self.app.agent_chat.get("1.0", "end"))
        card = self.app.order_card
        card.rows_button.invoke()
        self.app.update()
        self.assertIn("第 5 行 · 已排除 · D · 配送费", self.app.agent_chat.get("1.0", "end"))
        with patch("tkinter.messagebox.showinfo") as info:
            card.rules_button.invoke()
        self.assertIn("配送费 不算", info.call_args[0][1])
        # 临时反向覆盖后点撤销：回到长期规则的 140
        self.say("这次要算配送费")
        self.assertEqual(self.app.order_result["net"], 148)
        [c for c in self.app.order_cards if c.winfo_exists()][-1].undo_button.invoke()
        self.app.update()
        self.assertEqual(self.app.order_result["net"], 140)
        # 忘记：确认后长期规则清空，重启不复活
        with patch("tkinter.messagebox.askyesno", return_value=True):
            card.forget_button.invoke()
        self.app.update()
        self.assertEqual(business_rules.rules(self.rules), [])
        self.say("今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 148)
        self.assertIsNone(self.app.order_result.get("exclude") or None)

    def test_feedback_is_not_a_business_rule(self):
        from tb_autofill import feedback
        path = feedback.path_for(self.store)
        for _ in range(2):
            feedback.record(path, "not_useful", "太啰嗦")
        self.assertIn("更简洁", feedback.style_hint(path))
        self.assertEqual(business_rules.rules(self.rules), [])
        feedback.pause(path, True)
        self.assertEqual(feedback.style_hint(path), "")
        feedback.clear(path)
        self.assertEqual(feedback.style_hint(path), "")
        self.assertEqual(business_rules.rules(self.rules), [])


class DayScopeFollowUpTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from datetime import date
        self.enterContext(patch("tb_autofill.order_stats.local_today", return_value=date(2026, 12, 30)))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(path=self.root / "settings.json")
        self.rules = business_rules.path_for(self.store)
        self.book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        self.app = SimpleNamespace(store=self.store, office_attachment=self.book, order_path=None,
                                   order_info=None, order_scope="shop:朝阳店", order_result=None,
                                   order_exclude=set(), order_instruction=None, order_day=None,
                                   order_last_day=None, order_before=(None, None), order_stale=False,
                                   order_cards=[], order_mapping=None, order_last_text="",
                                   agent_chat=None, agent_input=None)
        order_flow.after_select(self.app)

    def test_day_rule_does_not_leak_to_other_shop_or_expire(self):
        order_flow._run(self.app, "今天不算配送费")
        self.assertEqual(self.app.order_result["net"], 140)
        # 同店同业务日、不带口令的跟话 → 仍按当天口径
        order_flow._run(self.app, "那今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 140)
        # 换店（同表头不同店）→ 别家店的当天口径不沿用
        self.app.order_scope = "shop:新店"
        order_flow._run(self.app, "今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 148)
        self.app.order_scope = "shop:朝阳店"
        # 换业务日 → 到期失效
        order_flow._run(self.app, "明天卖了多少", day=date(2026, 12, 31))
        self.assertEqual(self.app.order_result["exclude"], [])
        # 长期规则不受当天口令影响
        self.assertEqual(business_rules.rules(self.rules), [])

    def test_undo_day_rule_then_follow_up_not_restored(self):
        order_flow._run(self.app, "今天卖了多少")
        order_flow._run(self.app, "今天不算配送费")
        self.assertEqual(self.app.order_result["net"], 140)
        order_flow.undo(self.app)
        self.assertEqual(self.app.order_result["net"], 148)
        order_flow._run(self.app, "今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 148)

    def test_reverse_day_rule_this_time_only(self):
        order_flow._run(self.app, "今天不算配送费")
        order_flow._run(self.app, "这次要算配送费")
        self.assertEqual(self.app.order_result["net"], 148)
        # 明确口令只改这次；随后不带口令又回到当天口径 140
        order_flow._run(self.app, "今天卖了多少")
        self.assertEqual(self.app.order_result["net"], 140)
