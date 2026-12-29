"""C 阶段界面：最近对话的本地搜索、改名、置顶、草稿与生成中边界。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk
from tkinter import ttk

from tb_autofill import agent_ui, memory_store


class ChatHistoryUiTests(unittest.TestCase):
    def setUp(self):
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.geometry("960x680+0+0")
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
        app.recent_chats = tk.Frame(app)
        app.recent_chats.pack(fill="both", expand=True)
        self.db = memory_store.Archive(self.store.path.with_name("conversation.sqlite3"))
        self.db.save("general", "t1", "项目进度怎么安排", "第一轮回复", "https://api.deepseek.com")
        self.db.save("general", "t1", "继续说说风险", "第二轮回复")
        self.db.save("general", "t2", "同名对话", "另一个对话的回复")
        self.db.save("general", "t3", "同名对话", "特殊字符 %_ 的回复")
        self.db.save("project-x", "p1", "项目里的秘密", "不应出现在普通搜索")
        self.db.preference("general", "以后回答简短")
        app.update()
        self.app = app

    def _thread(self, thread):
        return next(item for item in self.db.threads("general") if item["thread"] == thread)

    def titles(self):
        return [w._title for w in self._items()]

    def _items(self):
        found = []

        def walk(widget):
            for child in widget.winfo_children():
                if child.__class__.__name__ == "NavItem" and getattr(child, "key", "") == "recent":
                    found.append(child)
                walk(child)
        walk(self.app.recent_chats)
        return found

    def test_recent_shows_search_same_name_threads_and_local_scope(self):
        app = self.app
        agent_ui._recent(app)
        app.update()
        self.assertEqual(len(self._items()), 3)
        self.assertEqual(self.titles().count("同名对话"), 2)
        self.assertTrue(hasattr(app, "recent_search"))

        app.recent_query_var.set("风险")
        app.recent_fill()
        app.update()
        self.assertEqual(len(self._items()), 1)

        app.recent_query_var.set("%_")
        app.recent_fill()
        app.update()
        self.assertEqual(len(self._items()), 1)
        matched = self.db.threads("general", "%_")
        self.assertEqual([item["thread"] for item in matched], ["t3"])

        app.recent_query_var.set("项目里的秘密")
        app.recent_fill()
        app.update()
        self.assertEqual(self._items(), [])
        labels = [w.cget("text") for w in app.recent_chats.winfo_children()[2].winfo_children()
                  if isinstance(w, tk.Label)]
        self.assertIn("没有匹配的对话", labels)

        app.recent_query_var.set("")
        app.recent_fill()
        app.update()
        self.assertEqual(len(self._items()), 3)

    def test_pin_unpin_order_and_persistence(self):
        app = self.app
        agent_ui._recent(app)
        app.update()
        agent_ui._pin_thread(app, self.db, "t2", True)
        app.update()
        self.assertEqual(self.titles()[0], "同名对话")
        reopened = memory_store.Archive(self.store.path.with_name("conversation.sqlite3"))
        self.assertTrue(reopened.threads("general")[0]["pinned"])
        self.assertEqual(reopened.threads("general")[0]["thread"], "t2")
        agent_ui._pin_thread(app, self.db, "t2", False)
        app.update()
        self.assertFalse(reopened.threads("general")[0]["pinned"])

    def test_rename_dialog_only_changes_title_not_original_or_destination(self):
        app = self.app
        agent_ui._recent(app)
        app.update()
        before_turns = self.db.search("general", "t1")
        before_prefs = self.db.preferences("general")
        before_dest = self.db.destination("general", "t1")
        win = agent_ui._rename_thread(app, self.db, "t1", "项目进度怎么安排")
        app.update()
        entry = next(w for w in win.winfo_children()[0].winfo_children() if isinstance(w, ttk.Entry))
        entry.delete(0, "end")
        entry.insert(0, "季度复盘准备")
        save = next(w for w in win.winfo_children()[0].winfo_children()[-1].winfo_children()
                    if isinstance(w, ttk.Button) and w.cget("text") == "保存")
        save.invoke()
        app.update()
        self.assertEqual(self._thread("t1")["title"], "季度复盘准备")
        self.assertEqual(self.db.search("general", "t1"), before_turns)
        self.assertEqual(self.db.preferences("general"), before_prefs)
        self.assertEqual(self.db.destination("general", "t1"), before_dest)
        reopened = memory_store.Archive(self.store.path.with_name("conversation.sqlite3"))
        self.assertEqual(next(x for x in reopened.threads("general") if x["thread"] == "t1")["title"], "季度复盘准备")
        # 留空恢复自动标题
        win = agent_ui._rename_thread(app, self.db, "t1", "季度复盘准备")
        app.update()
        entry = next(w for w in win.winfo_children()[0].winfo_children() if isinstance(w, ttk.Entry))
        entry.delete(0, "end")
        save = next(w for w in win.winfo_children()[0].winfo_children()[-1].winfo_children()
                    if isinstance(w, ttk.Button) and w.cget("text") == "保存")
        save.invoke()
        app.update()
        self.assertEqual(self._thread("t1")["title"], "项目进度怎么安排")

    def test_draft_protection_and_busy_boundary(self):
        app = self.app
        agent_ui._recent(app)
        app.update()
        app.agent_input.insert("1.0", "还没发出的草稿")
        with patch.object(agent_ui.messagebox, "askyesno", return_value=False) as ask, \
                patch.object(agent_ui.workspace, "navigate"):
            agent_ui._resume_thread(app, self.db, "t1")
            ask.assert_called_once()
        self.assertEqual(app.agent_chat.get("1.0", "end").strip(), "")
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "还没发出的草稿")
        with patch.object(agent_ui.messagebox, "askyesno", return_value=True), \
                patch.object(agent_ui.workspace, "navigate"):
            agent_ui._resume_thread(app, self.db, "t1")
        app.update()
        self.assertIn("第一轮回复", app.agent_chat.get("1.0", "end"))
        self.assertIn("第二轮回复", app.agent_chat.get("1.0", "end"))
        self.assertEqual(app.memory_thread, "t1")

        app.busy = True
        with patch.object(agent_ui.workspace, "navigate") as navigate:
            agent_ui._resume_thread(app, self.db, "t2")
            navigate.assert_not_called()
        self.assertIn("正在回复中", app.agent_chat.get("1.0", "end"))
        app.busy = False


if __name__ == "__main__":
    unittest.main()
