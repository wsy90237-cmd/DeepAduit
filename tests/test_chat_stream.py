"""普通聊天真流式、停止、断流与一键复制测试（合成数据 + 模拟传输，不联网）。"""

from __future__ import annotations

import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk

from tb_autofill import agent_ui, ai, memory_store


def event(content=None, *, reasoning=None, finish=None, role=None):
    delta = {}
    if role is not None:
        delta["role"] = role
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    return "data: " + json.dumps(
        {"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"


def raw_stream(*parts):
    return "".join(parts).encode("utf-8")


class StreamProtocolTests(unittest.TestCase):
    def client(self, transport):
        return ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=transport)

    def test_chinese_byte_split_and_reasoning_ignored(self):
        raw = raw_stream(": keep-alive\n\n", event(role="assistant"),
                         event("", reasoning="先想一想"), event("你好，", reasoning="内部推理"),
                         event("世界"), event("", finish="stop"), "data: [DONE]\n\n")
        chunks = [raw[i:i + 1] for i in range(len(raw))]
        seen = []
        client = self.client(lambda path, body: chunks)
        reply = client.general_chat([{"role": "user", "content": "打个招呼"}], on_delta=seen.append)
        self.assertEqual(reply, "你好，世界")
        self.assertEqual("".join(seen), "你好，世界")
        self.assertNotIn("推理", "".join(seen))

    def test_multiline_event_and_empty_deltas(self):
        # 把同一段 JSON 拆成两个 data: 行，按 SSE 规范以换行拼接后应还原为合法 JSON。
        raw = raw_stream(
            "event: message\ndata: " + json.dumps({"choices": [{"delta": {"content": "多行"}}]}, ensure_ascii=False)[:10] + "\n"
            "data: " + json.dumps({"choices": [{"delta": {"content": "多行"}}]}, ensure_ascii=False)[10:] + "\n\n",
            event("", finish=None), event(None, finish="stop"), "data: [DONE]\n\n")
        seen = []
        reply = self.client(lambda p, b: [raw]).general_chat([{"role": "user", "content": "x"}], on_delta=seen.append)
        self.assertEqual(reply, "多行")
        self.assertEqual(seen, ["多行"])

    def test_duplicate_finish_and_done_do_not_duplicate_text(self):
        raw = raw_stream(event("只写一次"), event("", finish="stop"), event("", finish="stop"),
                         "data: [DONE]\n\n", "data: [DONE]\n\n")
        reply = self.client(lambda p, b: [raw]).general_chat([{"role": "user", "content": "x"}], on_delta=lambda t: None)
        self.assertEqual(reply, "只写一次")

    def test_disconnect_without_finish_raises(self):
        raw = raw_stream(event("半截"))
        with self.assertRaises(ai.AIError):
            self.client(lambda p, b: [raw]).general_chat([{"role": "user", "content": "x"}], on_delta=lambda t: None)

    def test_finish_reason_length_is_incomplete(self):
        raw = raw_stream(event("很长"), event("", finish="length"), "data: [DONE]\n\n")
        with self.assertRaises(ai.AIError):
            self.client(lambda p, b: [raw]).general_chat([{"role": "user", "content": "x"}], on_delta=lambda t: None)

    def test_timeout_and_connection_errors_are_ai_error(self):
        def broken(path, body):
            yield event("开头")
            raise TimeoutError("timed out")
        with self.assertRaises(ai.AIError):
            self.client(broken).general_chat([{"role": "user", "content": "x"}], on_delta=lambda t: None)

        def reset(path, body):
            yield event("开头")
            raise ConnectionResetError("reset")
        with self.assertRaises(ai.AIError):
            self.client(reset).general_chat([{"role": "user", "content": "x"}], on_delta=lambda t: None)

    def test_cancel_before_and_during_stream(self):
        cancel = threading.Event()
        cancel.set()
        called = []
        with self.assertRaises(ai.StreamCancelled):
            self.client(lambda p, b: called.append(1) or [event("不应读取")]).general_chat(
                [{"role": "user", "content": "x"}], on_delta=lambda t: None, cancel=cancel)
        self.assertFalse(called)

        cancel = threading.Event()
        def slow(path, body):
            yield event("第一段")
            cancel.wait(2)
            yield event("第二段", finish="stop")
            yield "data: [DONE]\n\n"
        seen = []
        with self.assertRaises(ai.StreamCancelled):
            self.client(slow).general_chat([{"role": "user", "content": "x"}],
                                           on_delta=lambda t: (seen.append(t), cancel.set()), cancel=cancel)
        self.assertEqual(seen, ["第一段"])

    def test_transport_dict_still_non_stream_compatible(self):
        bodies = []
        def send(path, body):
            bodies.append(body)
            return {"choices": [{"message": {"content": "整段回复"}, "finish_reason": "stop"}]}
        seen = []
        reply = self.client(send).general_chat([{"role": "user", "content": "x"}], on_delta=seen.append)
        self.assertEqual(reply, "整段回复")
        self.assertEqual(seen, ["整段回复"])
        self.assertTrue(bodies[0]["stream"])

    def test_plain_general_chat_keeps_stream_false(self):
        bodies = []
        def send(path, body):
            bodies.append(body)
            return {"choices": [{"message": {"content": "好"}, "finish_reason": "stop"}]}
        self.assertEqual(self.client(send).general_chat([{"role": "user", "content": "你好"}]), "好")
        self.assertFalse(bodies[0]["stream"])


class StreamChatUiTests(unittest.TestCase):
    def setUp(self):
        # Release prior Tk cycles on the GUI thread before starting transport workers.
        import gc
        gc.collect()
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        self.addCleanup(app.update_idletasks)
        app.geometry("900x650+0+0")
        app.pages = {"agent": tk.Frame(app)}
        app.pages["agent"].pack(fill="both", expand=True)
        app.loaded_subject = app.scan = None
        app.rows = []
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
        app.busy = False
        app._post = app.queue.put

        def set_busy(busy, text=""):
            app.busy = busy
        app._set_busy = set_busy

        def async_run(text, work, done=None, *, guard_context=True, on_error=None):
            app.busy = True
            revision = app._context_revision if guard_context else None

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

    def pump(self, predicate=lambda: False, timeout=4.0):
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
            time.sleep(0.01)
        return predicate()

    def use(self, transport):
        client = ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat", transport=transport)
        patcher = patch.object(ai.DeepSeekClient, "from_store", classmethod(lambda cls, store: client))
        patcher.start()
        self.addCleanup(patcher.stop)
        return client

    def chat_text(self):
        return self.app.agent_chat.get("1.0", "end")

    def copy_labels(self):
        return [w for w in self.app.agent_chat.winfo_children()
                if isinstance(w, tk.Label) and w.cget("text") in {"复制", "已复制"}]

    def archive_rows(self):
        import sqlite3
        path = Path(self.tmp.name) / "conversation.sqlite3"
        if not path.exists():
            return []
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT question, reply FROM turns").fetchall()

    def test_first_delta_visible_before_last_chunk_and_archived_once(self):
        app = self.app
        release = threading.Event()
        def transport(path, body):
            yield event("第一段先到，")
            release.wait(4)
            yield event("最后一段后到。")
            yield event("", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "讲讲思路")
        agent_ui._general_chat(app, "讲讲思路")
        self.assertTrue(self.pump(lambda: "第一段先到，" in self.chat_text()),
                        f"首段应在最后一段前出现: {self.chat_text()!r}")
        self.assertNotIn("最后一段后到。", self.chat_text())
        self.assertTrue(app.agent_stop_btn.winfo_ismapped())
        self.assertEqual(self.archive_rows(), [])
        release.set()
        self.assertTrue(self.pump(lambda: not app.busy))
        text = self.chat_text()
        self.assertEqual(text.count("第一段先到，"), 1)
        self.assertIn("第一段先到，最后一段后到。", text)
        rows = self.archive_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "讲讲思路")
        self.assertEqual(rows[0][1], "第一段先到，最后一段后到。")
        labels = self.copy_labels()
        self.assertEqual(len(labels), 1)

    def test_stop_before_first_token_restores_draft_without_archive(self):
        app = self.app
        started = threading.Event()
        def transport(path, body):
            started.set()
            for _ in range(400):
                if getattr(app, "general_cancel", None) is not None and app.general_cancel.is_set():
                    return
                time.sleep(0.01)
            yield event("太晚了", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "等很久的问题")
        agent_ui._general_chat(app, "等很久的问题")
        self.assertTrue(self.pump(lambda: started.is_set()))
        agent_ui.stop(app)
        self.assertTrue(self.pump(lambda: not app.busy))
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "等很久的问题")
        self.assertIn("已停止", self.chat_text())
        self.assertNotIn("太晚了", self.chat_text())
        self.assertEqual(self.archive_rows(), [])
        self.assertEqual(self.copy_labels(), [])

    def test_stop_mid_stream_keeps_partial_marks_stopped_and_does_not_archive(self):
        app = self.app
        release = threading.Event()
        def transport(path, body):
            yield event("已经显示的一半")
            cancel = app.general_cancel
            if cancel is not None:
                cancel.wait(4)
            yield event("不应出现", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "写长一点")
        agent_ui._general_chat(app, "写长一点")
        self.assertTrue(self.pump(lambda: "已经显示的一半" in self.chat_text()))
        agent_ui.stop(app)
        self.assertTrue(self.pump(lambda: not app.busy))
        release.set()
        self.pump(timeout=0.2)
        text = self.chat_text()
        self.assertIn("已经显示的一半", text)
        self.assertIn("已停止", text)
        self.assertNotIn("不应出现", text)
        self.assertEqual(self.archive_rows(), [])
        self.assertEqual(self.copy_labels(), [])

    def test_disconnect_mid_stream_keeps_partial_marks_interrupted(self):
        app = self.app
        def transport(path, body):
            yield event("断流前的内容")
            raise ConnectionResetError("connection reset")
        self.use(transport)
        agent_ui._append_message(app, "me", "会断流")
        agent_ui._general_chat(app, "会断流")
        self.assertTrue(self.pump(lambda: not app.busy))
        text = self.chat_text()
        self.assertIn("断流前的内容", text)
        self.assertIn("已中断", text)
        self.assertEqual(self.archive_rows(), [])

    def test_error_before_first_token_restores_draft_and_does_not_overwrite_new_input(self):
        app = self.app
        def transport(path, body):
            raise TimeoutError("timed out")
            yield ""
        self.use(transport)
        agent_ui._append_message(app, "me", "第一条")
        agent_ui._general_chat(app, "第一条")
        self.assertTrue(self.pump(lambda: not app.busy))
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "第一条")
        self.assertIn("模型服务响应超时", self.chat_text())
        app.agent_input.delete("1.0", "end")
        app.agent_input.insert("1.0", "我已经在写新的内容")
        agent_ui._general_chat(app, "第一条")
        self.assertTrue(self.pump(lambda: not app.busy))
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "我已经在写新的内容")
        self.assertEqual(self.archive_rows(), [])

    def test_stop_then_send_another_message_without_pollution(self):
        app = self.app
        release = threading.Event()
        calls = []
        def transport(path, body):
            question = body["messages"][-1]["content"]
            calls.append(question)
            if len(calls) == 1:
                yield event("旧回复片段")
                cancel = app.general_cancel
                if cancel is not None:
                    cancel.wait(4)
                yield event("旧回复尾巴", finish="stop")
                yield "data: [DONE]\n\n"
            else:
                yield event("新回复完整", finish="stop")
                yield "data: [DONE]\n\n"
        self.use(transport)
        app.agent_input.insert("1.0", "解释一下复利效应")
        agent_ui._send(app)
        self.assertTrue(self.pump(lambda: "旧回复片段" in self.chat_text()))
        agent_ui.stop(app)
        self.assertTrue(self.pump(lambda: not app.busy))
        app.agent_input.insert("1.0", "第二个问题是什么")
        agent_ui._send(app)
        self.assertTrue(self.pump(lambda: not app.busy and "新回复完整" in self.chat_text()))
        release.set()
        self.pump(timeout=0.3)
        text = self.chat_text()
        self.assertIn("旧回复片段", text)
        self.assertNotIn("旧回复尾巴", text)
        self.assertEqual(text.count("新回复完整"), 1)
        rows = self.archive_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "第二个问题是什么")
        self.assertEqual(rows[0][1], "新回复完整")

    def test_clear_during_stream_discards_old_callbacks(self):
        app = self.app
        release = threading.Event()
        def transport(path, body):
            yield event("旧会话片段")
            cancel = app.general_cancel
            if cancel is not None:
                cancel.wait(4)
            yield event("迟到的尾巴", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "第一问")
        agent_ui._general_chat(app, "第一问")
        self.assertTrue(self.pump(lambda: "旧会话片段" in self.chat_text()))
        agent_ui._clear(app)
        self.assertTrue(self.pump(lambda: self.chat_text().strip() == ""))
        release.set()
        self.pump(timeout=0.4)
        self.assertEqual(self.chat_text().strip(), "")
        self.assertEqual(self.archive_rows(), [])
        self.assertFalse(app.busy)

    def test_scroll_up_is_not_forced_to_bottom_during_stream(self):
        app = self.app
        agent_ui._append_message(app, "agent", "已有历史\n" * 80)
        app.update()
        release = threading.Event()
        def transport(path, body):
            yield event("流式增量内容")
            release.wait(4)
            yield event("，结束。", finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "新问题")
        app.update()
        app.agent_chat.yview_moveto(0)
        app.update()
        agent_ui._general_chat(app, "新问题")
        self.assertTrue(self.pump(lambda: "流式增量内容" in self.chat_text()))
        self.assertEqual(app.agent_chat.yview()[0], 0)
        release.set()
        self.assertTrue(self.pump(lambda: not app.busy))
        self.assertEqual(app.agent_chat.yview()[0], 0)

    def test_copy_copies_only_message_text_and_works_after_history_restore(self):
        app = self.app
        reply = "第一段。\n\n**重点**：\n- 第一条\n- 第二条"
        def transport(path, body):
            yield event(reply, finish="stop")
            yield "data: [DONE]\n\n"
        self.use(transport)
        agent_ui._append_message(app, "me", "给我一段话")
        agent_ui._general_chat(app, "给我一段话")
        self.assertTrue(self.pump(lambda: not app.busy))
        labels = self.copy_labels()
        self.assertEqual(len(labels), 1)
        labels[0].copy()
        self.assertEqual(app.clipboard_get(), reply)
        self.assertEqual(labels[0].cget("text"), "已复制")
        app.agent_input.delete("1.0", "end")
        agent_ui._append_message(app, "agent", "恢复的历史回复\n第二行")
        restored = [w for w in self.copy_labels() if w is not labels[0]][-1]
        restored.copy()
        self.assertEqual(app.clipboard_get(), "恢复的历史回复\n第二行")


if __name__ == "__main__":
    unittest.main()
