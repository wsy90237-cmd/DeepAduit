"""D 阶段稳定性演练：100 轮长会话、连续十次停止重发、缩放与失败恢复。"""

from __future__ import annotations

import queue
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk

from tb_autofill import agent_ui, ai


def event(text=None, finish=None):
    return "data: " + __import__("json").dumps(
        {"choices": [{"delta": {"content": text} if text is not None else {}, "finish_reason": finish}]},
        ensure_ascii=False) + "\n\n"


class StabilityTests(unittest.TestCase):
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
        app.busy = False
        app.toggle_sidebar = lambda: None
        app._open_tb_review = lambda: None
        with patch.object(agent_ui, "refresh"):
            agent_ui.build(app)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SimpleNamespace(
            path=Path(self.tmp.name) / "settings.json",
            data={"ai_enabled": True, "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
            has_key=True, get_key=lambda endpoint="": "sk-test")
        app.store = self.store
        app.queue = queue.Queue()
        app._post = app.queue.put
        app._set_busy = lambda busy, text="": setattr(app, "busy", busy)

        def async_run(text, work, done=None, *, guard_context=True, on_error=None):
            app.busy = True

            def runner():
                try:
                    value = work()
                except Exception as exc:
                    app._post(lambda exc=exc: (app._set_busy(False), on_error(exc) if on_error else None))
                else:
                    app._post(lambda: (app._set_busy(False), done(value) if done else None))
            threading.Thread(target=runner, daemon=True).start()
        app._async = async_run
        app.update()
        self.app = app

    def pump(self, predicate=lambda: False, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                while True:
                    self.app.queue.get_nowait()()
            except queue.Empty:
                pass
            self.app.update()
            if predicate():
                return True
            time.sleep(0.005)
        return predicate()

    def use(self, transport):
        client = ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=transport)
        patcher = patch.object(ai.DeepSeekClient, "from_store", classmethod(lambda cls, store: client))
        patcher.start()
        self.addCleanup(patcher.stop)

    def archive_count(self):
        path = Path(self.tmp.name) / "conversation.sqlite3"
        if not path.exists():
            return 0
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT count(*) FROM turns").fetchone()[0]

    def test_hundred_turn_streaming_conversation(self):
        started = time.monotonic()
        def transport(path, body):
            question = body["messages"][-1]["content"]
            yield event(f"回复第 {question.split('#')[-1]} 轮。")
            yield event("", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        for index in range(1, 101):
            agent_ui._append_message(self.app, "me", f"问题#{index}")
            agent_ui._general_chat(self.app, f"问题#{index}")
            self.assertTrue(self.pump(lambda: not self.app.busy and f"回复第 {index} 轮。" in
                                      self.app.agent_chat.get("1.0", "end")), f"第 {index} 轮未完成")
        elapsed = time.monotonic() - started
        self.assertEqual(self.archive_count(), 100)
        text = self.app.agent_chat.get("1.0", "end")
        self.assertEqual(text.count("回复第 100 轮。"), 1)
        self.assertIn("回复第 1 轮。", text)
        self.assertLess(elapsed, 60.0)
        print(f"\n[stability] 100 turns in {elapsed:.2f}s, archive rows={self.archive_count()}")

    def test_ten_stop_and_resend_cycles_keep_archive_clean(self):
        app = self.app
        def transport(path, body):
            question = body["messages"][-1]["content"]
            if question.startswith("停"):
                yield event("旧片段")
                cancel = app.general_cancel
                if cancel is not None:
                    cancel.wait(4)
                yield event("旧尾巴", finish="stop")
                yield "data: [DONE]\n\n"
            else:
                yield event(f"完成 {question}", finish="stop")
                yield "data: [DONE]\n\n"
        self.use(transport)
        for index in range(10):
            app.agent_input.insert("1.0", f"停{index}")
            agent_ui._send(app)
            self.assertTrue(self.pump(lambda: "旧片段" in app.agent_chat.get("1.0", "end")))
            agent_ui.stop(app)
            self.assertTrue(self.pump(lambda: not app.busy))
            app.agent_input.insert("1.0", f"重发{index}")
            agent_ui._send(app)
            self.assertTrue(self.pump(lambda: not app.busy and f"完成 重发{index}" in
                                      app.agent_chat.get("1.0", "end")))
        text = app.agent_chat.get("1.0", "end")
        self.assertNotIn("旧尾巴", text)
        self.assertEqual(self.archive_count(), 10)
        self.assertEqual(text.count("完成 重发9"), 1)

    def test_resize_table_code_chinese_wrap_and_failure_recovery(self):
        app = self.app
        reply = ("### 汇总表\n\n| 月份 | 金额 |\n| --- | --- |\n| 1月 | 3,978 |\n| 2月 | 3,876 |\n\n"
                 "```python\nprint('代码块原样保留')\n```\n\n" + "这是一段很长的中文说明，" * 12)
        def ok(path, body):
            yield event(reply, finish="stop")
            yield "data: [DONE]\n\n"
        self.use(ok)
        agent_ui._append_message(app, "me", "给我表格和代码")
        agent_ui._general_chat(app, "给我表格和代码")
        self.assertTrue(self.pump(lambda: not app.busy))
        for geometry in ("460x610+0+0", "940x650+0+0", "900x650+0+0"):
            app.geometry(geometry)
            app.update()
        text = app.agent_chat.get("1.0", "end")
        self.assertIn("3,978", text)
        self.assertIn("代码块原样保留", text)
        self.assertEqual(self.archive_count(), 1)
        # 失败后恢复：首段前失败放回原稿，重发成功，只归档一次
        def fail(path, body):
            raise TimeoutError("timed out")
            yield ""
        self.use(fail)
        app.agent_input.insert("1.0", "会失败的一条")
        agent_ui._send(app)
        self.assertTrue(self.pump(lambda: not app.busy and "超时" in app.agent_chat.get("1.0", "end")))
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "会失败的一条")
        self.use(ok)
        agent_ui._send(app)
        self.assertTrue(self.pump(lambda: not app.busy))
        self.assertEqual(self.archive_count(), 2)


if __name__ == "__main__":
    unittest.main()
