import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from tb_autofill import agent_ui, ledger_chat
from tb_autofill.agent import AgentEvent


class ChatNavigationTests(unittest.TestCase):
    def setUp(self):
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.geometry("900x650+0+0")
        app.pages = {"agent": tk.Frame(app)}
        app.pages["agent"].pack(fill="both", expand=True)
        app.loaded_subject = app.scan = None
        app.rows = []
        app.toggle_sidebar = Mock()
        app._open_tb_review = Mock()
        with patch.object(agent_ui, "refresh"):
            agent_ui.build(app)
        app.update()
        self.app = app

    @patch.object(agent_ui.theme, "motion_enabled", return_value=True)
    def test_activity_shows_actual_step_before_reply_and_stops(self, _motion):
        app = self.app
        agent_ui._append_message(app, "me", "核对账套")
        agent_ui._on_event(app, AgentEvent(1, "", "thinking", "思考中"))
        app.update()
        self.assertTrue(app.agent_spinner.winfo_ismapped())
        self.assertIn("等待模型回复", app.agent_live.cget("text"))
        self.assertIsNone(app.agent_turn_avatar)
        timer = app.agent_spin_timer
        start = app.agent_spinner.itemcget("arc", "start")
        agent_ui._on_event(app, AgentEvent(2, "", "progress", "正在编制 3/9 · 货币资金"))
        self.assertEqual(app.agent_spin_timer, timer)
        self.assertEqual(app.agent_live.cget("text"), "正在编制 3/9 · 货币资金")
        app.update_idletasks()
        track, fill = app.agent_progress_track, app.agent_progress_fill
        self.assertTrue(track.winfo_ismapped())
        self.assertAlmostEqual(fill.winfo_width(), track.winfo_width() / 3, delta=1)
        agent_ui._live_status(app, "正在回读底稿 5/9")
        app.update_idletasks()
        self.assertAlmostEqual(fill.winfo_width(), track.winfo_width() * 5 / 9, delta=1)
        agent_ui._live_status(app, "正在回读底稿")
        app.update_idletasks()
        self.assertFalse(track.winfo_ismapped())
        app.agent_spin_started -= 2
        app.after(100, app.quit)
        app.mainloop()
        self.assertNotEqual(app.agent_spinner.itemcget("arc", "start"), start)
        self.assertNotEqual(app.agent_elapsed.cget("text"), "0:00")
        agent_ui._live_status(app)
        app.update()
        self.assertIsNone(app.agent_spin_timer)
        self.assertFalse(app.agent_spinner.winfo_ismapped())

    def test_status_questions_follow_the_task_without_dispatching(self):
        app = self.app
        app.busy, app._context_revision = False, 1
        def ask(text):
            app.agent_input.insert("1.0", text)
            app.update()
            self.assertIn("本地处理", app.agent_scope_btn.cget("text"))
            app.agent_start_btn.invoke()
            return app.agent_chat.get("1.0", "end-1c").strip().splitlines()[-1]

        self.assertIn("还没开始查账", ask("你在干嘛？"))
        answers = []
        agent_ui.prompt_question(app, "请选择处理方式", ("本地生成",), answers.append, notify=False)
        self.assertIn("等你确认", ask("在忙什么呢"))
        self.assertEqual(answers, [])
        agent_ui._dismiss_prompt(app)
        app.busy = True
        agent_ui._live_status(app, "正在编制 3/8 · 银行存款")
        # update() 可能跨过一帧，Tk 会重新分配 after ID。检查任务没有重启且定时器仍然有效。
        started = app.agent_spin_started
        self.assertIn("第 3 册", ask("做到哪了"))
        self.assertEqual(started, app.agent_spin_started)
        self.assertIn(app.agent_spin_timer, app.tk.splitlist(app.tk.call("after", "info")))
        app.agent_input.insert("1.0", "生成全套底稿")
        app.agent_start_btn.invoke()
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "生成全套底稿")
        app.agent_input.delete("1.0", "end")
        agent_ui._live_status(app)
        app.busy = False
        from tempfile import TemporaryDirectory
        from pathlib import Path
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "异常线索.html").touch()
            pending = ["全年 200 张凭证，14 条待核线索，详见《异常线索.html》。", "待查"]
            agent_ui._paper_status(app, Mock(app_revision=1, subject_label="星河"), 8, pending, Path(tmp),
                                     ["先看 · 记-03"], [dict(kind="客商不符", date="2025-03-12",
                                     voucher="记-19", evidence="甲户挂乙户", next_step="请核对回单")])
            self.assertIn("14 条待核线索", ask("好了吗"))
            self.assertIn("请核对回单", ask("哪些客商挂错了？"))
            self.assertIn("甲户挂乙户", app.agent_chat.get("1.0", "end"))
            ask("查出什么了？")
            self.assertIn("记-03", app.agent_chat.get("1.0", "end"))
            self.assertTrue(any(w.cget("text") == "异常线索" for w in app.agent_chat.winfo_children()
                                if w.winfo_class() == "TButton"))
        app._context_revision += 1
        self.assertNotIn("星河", ask("你现在在干嘛呢？"))
        self.assertNotIn("星河", ask("有什么异常？"))
        app.update()

    @patch.object(agent_ui.theme, "motion_enabled", return_value=False)
    def test_reduced_motion_preserves_step_count_and_uptime(self, _motion):
        app = self.app
        initial = app.agent_spinner.itemcget("arc", "start")
        agent_ui._live_status(app, "正在生成询证函 2/6")
        app.update()
        self.assertEqual(app.agent_spinner.itemcget("arc", "start"), initial)
        self.assertEqual(app.agent_elapsed.cget("text"), "0:00")
        self.assertTrue(app.agent_progress_track.winfo_ismapped())
        agent_ui._live_status(app)

    def test_compact_layout_preserves_quick_actions_and_rewraps_messages(self):
        app = self.app
        agent_ui._refresh_shortcuts(app)
        app.update()
        actions = app.agent_shortcuts.winfo_children()
        app.attachment_options()[-1][1]()
        self.assertIn("试跑全套底稿", app.agent_input.get("1.0", "end"))
        app.geometry("460x610")
        app.update()
        self.assertTrue(all(b.winfo_ismapped() for b in actions))
        self.assertLessEqual(app.agent_shortcuts.winfo_width(), app.agent_shortcuts.master.winfo_width())
        agent_ui._append_message(app, "me", "核查这些科目的明细和发生额，" * 6)
        app.update()
        holder = app.agent_bubbles[0][1]
        narrow = holder.message.cget("text").count("\n")
        app.geometry("940x650")
        app.update()
        self.assertLess(holder.message.cget("text").count("\n"), narrow)

    def test_dxn_trial_is_an_editable_draft(self):
        app = self.app
        agent_ui._refresh_shortcuts(app)
        app.attachment_options()[-1][1]()
        self.assertEqual(app.agent_input.get("1.0", "end-1c"),
                         "读取鼎信诺账套，用DeepSeek试跑全套底稿，生成银行和往来询证函，负数客商重分类")
        self.assertFalse(app.agent_chat.get("1.0", "end-1c"))

    def test_composer_menu_select_and_close(self):
        app = self.app
        app.busy = False
        app.update()
        app.permission_picker.invoke()
        app.update()
        popup = app.composer_menu
        self.assertTrue(popup.winfo_ismapped())
        self.assertLessEqual(popup.winfo_y()+popup.winfo_height(), app.winfo_height())
        popup.event_generate("<ButtonPress-1>", x=28, y=agent_ui.theme.px(app, 48))
        app.update()
        self.assertEqual(app.assistant_permissions.mode, "只读")
        self.assertIsNone(app.composer_menu)

    def test_general_chat_does_not_interrupt_plain_messages(self):
        app = self.app
        app.store = Mock(path=None)
        app._async = Mock()
        app.agent_running = app.busy = False
        with patch.object(agent_ui.ai.DeepSeekClient, "from_store") as connect, patch.object(
                agent_ui.messagebox, "askyesno", return_value=False) as ask:
            connect.return_value.key = "synthetic"
            agent_ui._general_chat(app, "你好")
            ask.assert_not_called()
            app._async.assert_called_once()
            app._async.reset_mock()
            app.office_root = "synthetic"
            agent_ui._general_chat(app, "处理文件")
            ask.assert_called_once()
            app._async.assert_not_called()
            app.update()

    def test_scroll_cancels_pending_follow(self):
        app = self.app
        chat = app.agent_chat
        agent_ui._append_message(app, "agent", "核查余额\n" * 80)
        app.update()
        app.follow_trial = True
        agent_ui._append_message(app, "agent", "已完成")
        chat.event_generate("<MouseWheel>", delta=120)
        chat.yview_moveto(0)
        app.update()
        self.assertFalse(app.follow_trial)
        self.assertEqual(chat.yview()[0], 0)

    def test_confirmation_suggestion_requires_send(self):
        app = self.app
        app.loaded_subject, app.rows = object(), [object()]
        agent_ui._refresh_shortcuts(app)
        app.agent_shortcuts.winfo_children()[-2].invoke()
        self.assertIn("银行询证函和往来询证函", app.agent_input.get("1.0", "end"))
        self.assertFalse(app.agent_chat.get("1.0", "end-1c"))

    def test_financial_reply_preserves_grouped_amount_with_unit(self):
        app = self.app
        agent_ui._append_message(app, "agent", "二、资产结构\n- 其他应收款变动 81,759,783.28 元，需进一步核对。")
        app.update()
        chat = app.agent_chat
        self.assertTrue(chat.tag_ranges("agent_heading"))
        self.assertIn("81,759,783.28\u202f元， 需进一步核对", chat.get("1.0", "end"))
        self.assertTrue(app.agent_input_hint.winfo_ismapped())
        app.agent_input.insert("1.0", "检查\n大额分录\n并列出依据")
        app.update()
        self.assertFalse(app.agent_input_hint.winfo_ismapped())
        self.assertEqual(int(app.agent_input.cget("height")), 3)

    def test_shortcuts_track_ledger_and_scan_without_sending(self):
        app = self.app
        agent_ui._refresh_shortcuts(app)
        with patch.object(ledger_chat, "browse") as browse:
            app.attachment_options()[0][1]()
            browse.assert_called_once_with(app)
        app.loaded_subject = object()
        app.rows = [object()]
        agent_ui._refresh_shortcuts(app)
        app.agent_shortcuts.winfo_children()[-1].invoke()
        self.assertTrue(ledger_chat.balance_query(app.agent_input.get("1.0", "end-1c")))
        self.assertEqual(app.agent_chat.get("1.0", "end-1c"), "")
        app.scan = object()
        app.agent_review_btn.configure(state="normal")
        agent_ui._refresh_shortcuts(app)
        app.agent_shortcuts.winfo_children()[1].invoke()
        app._open_tb_review.assert_called_once()

    def test_reading_history_does_not_jump_to_incoming_reply(self):
        app = self.app
        chat = app.agent_chat
        agent_ui._append_message(app, "agent", "余额核对\n" * 80)
        app.update()
        chat.yview_moveto(0)
        app.update()
        latest = next(w for w in chat.master.winfo_children() if w.winfo_manager() == "place" and w.winfo_ismapped() and isinstance(w, tk.ttk.Button))
        agent_ui._append_message(app, "agent", "已完成")
        agent_ui._show_delivery(app, 2)
        app.update()
        self.assertEqual(chat.yview()[0], 0)
        latest.invoke()
        app.update()
        self.assertEqual(chat.yview()[1], 1)
        self.assertFalse(latest.winfo_ismapped())
