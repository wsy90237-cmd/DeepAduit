"""流式协议与通用对话增量显示的独立验收测试（合成数据、模拟传输，不联网）。"""

import json
import queue
import socket
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from tb_autofill import agent_ui, ai, memory_store

KEY = "sk-synthetic-independent"
MESSAGES = [{"role": "user", "content": "你好"}]


def sse(obj):
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def make_client(factory):
    calls = []

    def transport(path, payload):
        calls.append((path, payload))
        result = factory(path, payload)
        if isinstance(result, BaseException):
            raise result
        return result

    return ai.DeepSeekClient(KEY, "deepseek-chat", transport=transport), calls


class GeneralChatStreamProtocolTests(unittest.TestCase):
    def test_default_call_keeps_non_streaming_payload(self):
        response = {"choices": [{"finish_reason": "stop", "message": {"content": "  完整回复  "}}]}
        client, calls = make_client(lambda path, payload: response)
        self.assertEqual(client.general_chat(MESSAGES), "完整回复")
        self.assertEqual(calls[0][0], "/chat/completions")
        self.assertIs(calls[0][1]["stream"], False)

    def test_dict_response_with_on_delta_is_emitted_once(self):
        response = {"choices": [{"finish_reason": "stop", "message": {"content": " 兼容回复 "}}]}
        client, calls = make_client(lambda path, payload: response)
        deltas = []
        result = client.general_chat(MESSAGES, on_delta=deltas.append)
        self.assertIs(calls[0][1]["stream"], True)
        self.assertEqual(result, "兼容回复")
        self.assertEqual(len(deltas), 1)
        self.assertEqual(deltas[0].strip(), "兼容回复")

    def test_sse_only_emits_content_and_skips_reasoning_and_empty(self):
        raw = [
            sse({"choices": [{"delta": {"reasoning_content": "内部推理", "content": ""}}]}),
            sse({"choices": [{"delta": {"reasoning_content": "继续推理"}}]}),
            sse({"choices": [{"delta": {"content": None}}]}),
            sse({"choices": [{"delta": {"content": "第一段"}}]}),
            sse({"choices": [{"delta": {"content": "，第二段。"}, "finish_reason": "stop"}]}),
            "data: [DONE]\n\n",
        ]
        client, calls = make_client(lambda path, payload: iter(raw))
        deltas = []
        result = client.general_chat(MESSAGES, on_delta=deltas.append)
        self.assertIs(calls[0][1]["stream"], True)
        self.assertEqual(result, "第一段，第二段。")
        self.assertEqual(deltas, ["第一段", "，第二段。"])
        self.assertEqual("".join(deltas), result)
        self.assertNotIn("内部推理", "".join(deltas))

    def test_multiline_data_and_ignored_sse_fields(self):
        raw = [
            ": keep-alive\n\n",
            "event: message\nid: 42\nretry: 1000\n\n",
            'data: {"choices":[{"delta":\n'
            ": 事件内注释\n"
            'data:{"content":"多行拼接"},"finish_reason":"stop"}]}\n\n',
            "data: [DONE]\n\n",
        ]
        client, _ = make_client(lambda path, payload: iter(raw))
        deltas = []
        result = client.general_chat(MESSAGES, on_delta=deltas.append)
        self.assertEqual(result, "多行拼接")
        self.assertEqual("".join(deltas), result)

    def test_utf8_bytes_split_inside_chinese_characters(self):
        text = "审计底稿：银行存款余额 1,234.56 元"
        raw = (sse({"choices": [{"delta": {"content": text}, "finish_reason": "stop"}]})
               + "data: [DONE]\n\n").encode("utf-8")
        chunks = [raw[i:i + 1] for i in range(len(raw))]
        # 确认测试确实把一个汉字的 3 个字节拆到了 3 个 chunk。
        first = "审".encode("utf-8")
        start = raw.index(first)
        self.assertTrue(all(isinstance(chunks[start + i], bytes) for i in range(3)))
        client, _ = make_client(lambda path, payload: iter(chunks))
        deltas = []
        result = client.general_chat(MESSAGES, on_delta=deltas.append)
        self.assertEqual(result, text)
        self.assertEqual("".join(deltas), text)

    def test_duplicate_finish_reason_and_done_do_not_duplicate_text(self):
        raw = [
            sse({"choices": [{"delta": {"content": "唯一正文"}, "finish_reason": "stop"}]}),
            sse({"choices": [{"delta": {}, "finish_reason": "stop"}]}),
            "data: [DONE]\n\n",
            "data: [DONE]\n\n",
        ]
        client, _ = make_client(lambda path, payload: iter(raw))
        deltas = []
        result = client.general_chat(MESSAGES, on_delta=deltas.append)
        self.assertEqual(result, "唯一正文")
        self.assertEqual("".join(deltas), "唯一正文")

    def test_incomplete_or_empty_stream_raises_ai_error(self):
        cases = {
            "length": [
                sse({"choices": [{"delta": {"content": "半截"}, "finish_reason": "length"}]}),
                "data: [DONE]\n\n",
            ],
            "abrupt_end": [sse({"choices": [{"delta": {"content": "半截"}}]})],
            "empty": [
                sse({"choices": [{"delta": {"content": ""}, "finish_reason": "stop"}]}),
                "data: [DONE]\n\n",
            ],
            "whitespace_only": [
                sse({"choices": [{"delta": {"content": "   \n "}, "finish_reason": "stop"}]}),
                "data: [DONE]\n\n",
            ],
        }
        for name, raw in cases.items():
            with self.subTest(case=name):
                client, _ = make_client(lambda path, payload, raw=raw: iter(raw))
                with self.assertRaises(ai.AIError):
                    client.general_chat(MESSAGES, on_delta=lambda piece: None)

    def test_mid_stream_transport_errors_become_ai_error_without_secrets(self):
        errors = (
            ("timeout", TimeoutError("read timed out")),
            ("socket_timeout", socket.timeout("timed out")),
            ("oserror", OSError("connection reset")),
        )
        for name, error in errors:
            with self.subTest(case=name):
                def factory(path, payload, error=error):
                    def stream():
                        yield sse({"choices": [{"delta": {"content": "部分"}}]})
                        raise error
                    return stream()
                client, _ = make_client(factory)
                with self.assertRaises(ai.AIError) as caught:
                    client.general_chat(MESSAGES, on_delta=lambda piece: None)
                self.assertNotIsInstance(caught.exception, OSError)
                message = str(caught.exception)
                self.assertNotIn(KEY, message)
                self.assertNotIn("Traceback", message)
                self.assertIsNone(caught.exception.__cause__)
                self.assertTrue(caught.exception.__context__ is None
                                or caught.exception.__suppress_context__)

    def test_transport_raising_before_iteration_becomes_ai_error(self):
        client, _ = make_client(lambda path, payload: OSError("connection reset"))
        with self.assertRaises(ai.AIError):
            client.general_chat(MESSAGES, on_delta=lambda piece: None)

    def test_pre_set_cancel_raises_stream_cancelled(self):
        self.assertTrue(issubclass(ai.StreamCancelled, ai.AIError))
        cancel = threading.Event()
        cancel.set()
        raw = [
            sse({"choices": [{"delta": {"content": "不应返回"}, "finish_reason": "stop"}]}),
            "data: [DONE]\n\n",
        ]
        client, _ = make_client(lambda path, payload: iter(raw))
        with self.assertRaises(ai.StreamCancelled):
            client.general_chat(MESSAGES, on_delta=lambda piece: None, cancel=cancel)

    def test_cancel_during_read_raises_stream_cancelled(self):
        cancel = threading.Event()

        def factory(path, payload):
            def stream():
                yield sse({"choices": [{"delta": {"content": "第一段"}}]})
                cancel.set()
                yield sse({"choices": [{"delta": {"content": "第二段"}, "finish_reason": "stop"}]})
                yield "data: [DONE]\n\n"
            return stream()

        client, _ = make_client(factory)
        deltas = []
        with self.assertRaises(ai.StreamCancelled):
            client.general_chat(MESSAGES, on_delta=deltas.append, cancel=cancel)


class GeneralChatStreamUiTests(unittest.TestCase):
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
        app.toggle_sidebar = Mock()
        app._open_tb_review = Mock()
        with patch.object(agent_ui, "refresh"):
            agent_ui.build(app)
        app.update()
        self.app = app

    @staticmethod
    def chat_text(app):
        return app.agent_chat.get("1.0", "end-1c")

    def drain(self, app):
        while True:
            try:
                action = app.queue.get_nowait()
            except queue.Empty:
                break
            action()
        app.update()

    def pump(self, app, condition, timeout):
        deadline = time.monotonic() + timeout
        while True:
            self.drain(app)
            if condition():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)

    def test_reply_streams_into_chat_before_final_chunk_and_archives_once(self):
        app = self.app
        app.queue = queue.Queue()
        app._post = app.queue.put
        app._set_busy = Mock()

        def fake_async(text, work, done=None, *, guard_context=True, on_error=None):
            def runner():
                try:
                    value = work()
                except Exception as exc:
                    if on_error:
                        app._post(lambda exc=exc: on_error(exc))
                else:
                    if done:
                        app._post(lambda value=value: done(value))
            threading.Thread(target=runner, daemon=True).start()

        app._async = fake_async
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app.store = Mock(path=Path(tmp.name) / "settings.json")

        gate = threading.Event()
        payloads = []

        def transport(path, payload):
            payloads.append(payload)

            def stream():
                yield sse({"choices": [{"delta": {"content": "首段正文，"}}]})
                if not gate.wait(10):
                    raise TimeoutError("gate")
                yield sse({"choices": [{"delta": {"content": "尾段正文。"}, "finish_reason": "stop"}]})
                yield "data: [DONE]\n\n"

            return stream()

        client = ai.DeepSeekClient(KEY, "deepseek-chat", transport=transport)
        db = Mock()
        db.context.return_value = []
        db.preferences.return_value = []
        db.destination.return_value = ""
        reply = "首段正文，尾段正文。"

        try:
            with patch.object(agent_ui.ai.DeepSeekClient, "from_store", return_value=client), \
                    patch.object(memory_store, "current", return_value=(db, "general", "thread")), \
                    patch.object(memory_store, "scope", return_value="general"):
                agent_ui._general_chat(app, "你好")
                appeared = self.pump(app, lambda: "首段正文" in self.chat_text(app), 5)
                current = self.chat_text(app)
                self.assertTrue(appeared, f"最后一段抵达前未显示首段正文：{current!r}")
                self.assertNotIn("尾段正文", current)
                self.assertTrue(payloads and payloads[0].get("stream") is True)

                gate.set()
                finished = self.pump(
                    app, lambda: db.save.called and "尾段正文" in self.chat_text(app), 5)
                self.assertTrue(finished, f"流式回复未正常结束：{self.chat_text(app)!r}")
                # 再多驱动几轮，确认完成后没有重复追加或重复归档。
                for _ in range(5):
                    self.pump(app, lambda: False, 0.02)
                final = self.chat_text(app)
                self.assertEqual(final.count(reply), 1, final)
                self.assertEqual(final.count("尾段正文"), 1, final)
                self.assertEqual(db.save.call_count, 1)
                self.assertEqual(db.save.call_args[0][3], reply)
        finally:
            gate.set()


if __name__ == "__main__":
    unittest.main()
