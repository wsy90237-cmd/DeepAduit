"""A4 输出克制：单标题限字请求只交付一行一个标题，多备选和长文不截断。"""

from __future__ import annotations

import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tb_autofill import ai, output_contract


def sse(text=None, finish=None):
    delta = {"content": text} if text is not None else {}
    return "data: " + json.dumps(
        {"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False) + "\n\n"


class ContractParsingTests(unittest.TestCase):
    def test_single_title_with_limit_variants(self):
        self.assertEqual(output_contract.for_question("给这个故事起个名字，六个字以内，只给一个。"),
                         {"kind": "single_title", "max_chars": 6})
        self.assertEqual(output_contract.for_question("帮这个故事取个标题，不超过5个字，只要一个。"),
                         {"kind": "single_title", "max_chars": 5})
        self.assertEqual(output_contract.for_question("给这个故事起名，十个字以内，仅给一个。"),
                         {"kind": "single_title", "max_chars": 10})

    def test_multiple_candidates_and_normal_long_text_not_constrained(self):
        self.assertIsNone(output_contract.for_question("给这个故事起三个名字，六个字以内。"))
        self.assertIsNone(output_contract.for_question("给这个故事起个名字，给我三个备选。"))
        self.assertIsNone(output_contract.for_question("写一段五百字的产品介绍，不要只给一个想法。"))
        self.assertIsNone(output_contract.for_question("帮我写一段雨季施工注意事项，正常长文就行。"))

    def test_enforce_single_line_and_no_draft_or_explanation(self):
        contract = {"kind": "single_title", "max_chars": 6}
        cases = {
            "《旧衬衫》": "旧衬衫",
            "标题：旧衬衫\n\n备选：《补丁》\n解释：因为故事讲的是缝补旧衬衫。": "旧衬衫",
            "旧衬衫\n不对，应该叫《补丁》": "补丁",
            "**《补丁》**": "补丁",
            "1. 旧衬衫\n2. 补丁": "旧衬衫",
            "《缝补旧衬衫的夜晚》": "缝补旧衬衫",
            "补丁（6字以内）": "补丁",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                value = output_contract.enforce(raw, contract)
                self.assertEqual(value, expected)
                self.assertNotIn("\n", value)
                self.assertLessEqual(len(value), 6)

    def test_long_normal_reply_unchanged_without_contract(self):
        text = "雨季施工需要注意排水、边坡防护、材料防潮和临时用电安全。" * 20
        self.assertEqual(output_contract.enforce(text, None), text.strip())


class RestraintClientTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ai.constitution, "load", return_value=None))

    def client(self, payload):
        return ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat",
                                 transport=lambda path, body: payload())

    def test_nonstream_single_title_is_enforced(self):
        messy = "《旧衬衫》\n\n我觉得也可以叫《补丁》。\n其实不对，改成《雨夜》，解释：更贴合结尾。"
        client = self.client(lambda: {
            "choices": [{"message": {"content": messy}, "finish_reason": "stop"}]})
        value = client.general_chat([{"role": "user",
                                      "content": "给这个故事起个名字，六个字以内，只给一个。"}])
        self.assertEqual(value, "雨夜")
        self.assertNotIn("解释", value)
        self.assertNotIn("旧衬衫", value)

    def test_stream_single_title_buffers_and_shows_only_final_title(self):
        chunks = ["《旧衬衫》\n\n", "我觉得也可以叫《补丁》。\n", "不对，改成《雨夜》，解释：更贴合结尾。"]
        raw = "".join(sse(chunk) for chunk in chunks) + sse(finish="stop") + "data: [DONE]\n\n"
        seen = []
        value = self.client(lambda: [raw.encode("utf-8")]).general_chat(
            [{"role": "user", "content": "给这个故事起个名字，六个字以内，只给一个。"}],
            on_delta=seen.append)
        self.assertEqual(value, "雨夜")
        self.assertEqual(seen, ["雨夜"])

    def test_multiple_candidates_and_long_reply_are_not_truncated(self):
        multiple = "1. 旧衬衫\n2. 补丁\n3. 雨夜"; 
        raw = sse(multiple, finish="stop") + "data: [DONE]\n\n"
        seen = []
        value = self.client(lambda: [raw.encode("utf-8")]).general_chat(
            [{"role": "user", "content": "给这个故事起三个名字，六个字以内。"}],
            on_delta=seen.append)
        self.assertEqual(value, multiple.strip())
        self.assertEqual("".join(seen), multiple)

        long_text = "雨季施工需要注意排水、边坡防护、材料防潮和临时用电安全。" * 20
        client = self.client(lambda: {
            "choices": [{"message": {"content": long_text}, "finish_reason": "stop"}]})
        value = client.general_chat([{"role": "user",
                                      "content": "帮我写一段雨季施工注意事项，正常长文就行。"}])
        self.assertEqual(value, long_text)


class RestraintUiTests(unittest.TestCase):
    def setUp(self):
        import gc
        import tkinter as tk
        gc.collect()
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        from tb_autofill import agent_ui
        self.agent_ui, self.tk = agent_ui, tk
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

    def pump(self, predicate=lambda: False, timeout=5.0):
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

    def test_stream_ui_shows_only_clean_single_title(self):
        app = self.app
        self.enterContext(patch.object(ai.constitution, "load", return_value=None))
        chunks = ["《旧衬衫》\n\n", "备选：《补丁》\n", "不对，改成《雨夜》，解释：更贴合结尾。"]
        raw = "".join(sse(chunk) for chunk in chunks) + sse(finish="stop") + "data: [DONE]\n\n"
        client = ai.DeepSeekClient("sk-" + "a" * 32, "deepseek-chat",
                                   transport=lambda path, body: [raw.encode("utf-8")])
        self.enterContext(patch.object(ai.DeepSeekClient, "from_store",
                                       classmethod(lambda cls, store: client)))
        question = "给这个故事起个名字，六个字以内，只给一个。"
        self.agent_ui._append_message(app, "me", question)
        self.agent_ui._general_chat(app, question)
        self.assertTrue(self.pump(lambda: not app.busy))
        text = app.agent_chat.get("1.0", "end")
        self.assertIn("雨夜", text)
        self.assertEqual(text.count("雨夜"), 1)
        self.assertNotIn("旧衬衫", text)
        self.assertNotIn("补丁", text)
        self.assertNotIn("解释", text)
        self.assertNotIn("不对", text)


if __name__ == "__main__":
    unittest.main()
