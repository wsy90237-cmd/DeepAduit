import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from tb_autofill import agent_ui, ledger_chat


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

    def test_shortcuts_track_ledger_and_scan_without_sending(self):
        app = self.app
        agent_ui._refresh_shortcuts(app)
        with patch.object(ledger_chat, "browse") as browse:
            app.agent_shortcuts.winfo_children()[0].invoke()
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
