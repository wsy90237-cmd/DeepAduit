"""B 阶段：单文件按月汇总的结构化结果、结果卡、安全复制与带入下一问。"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tkinter as tk
from openpyxl import Workbook

from tb_autofill import agent_ui, ai, office, result_card, workspace_tools
from tb_autofill.permissions import Permissions


def make_source(path, rows, header=("月份", "金额", "备注")):
    book = Workbook()
    sheet = book.active
    sheet.append(list(header))
    for row in rows:
        sheet.append(list(row))
    book.save(path)
    book.close()


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class SummarizeResultTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.source = self.root / "source.xlsx"
        rows = [(f"{i % 3 + 1}月", i, "private") for i in range(1, 154)]
        make_source(self.source, rows)

    def test_structured_result_matches_local_numbers_and_source_unchanged(self):
        before = digest(self.source)
        info = {}
        out, name = workspace_tools.summarize(
            self.root, "source.xlsx",
            json.dumps({"group": "月份", "amount": "金额", "output": "汇总结果.xlsx"}, ensure_ascii=False),
            Permissions(), "按月汇总生成汇总结果.xlsx", threading.Event(), info=info)
        self.assertEqual(name, "汇总结果.xlsx")
        self.assertEqual(info["rows"], 153)
        self.assertEqual(info["groups"], 3)
        self.assertEqual(info["total"], Decimal("11781"))
        self.assertEqual(dict(info["items"]), {"1月": Decimal("3978"), "2月": Decimal("3876"), "3月": Decimal("3927")})
        self.assertEqual(info["max_groups"], ["1月"])
        self.assertEqual(info["min_groups"], ["2月"])
        self.assertEqual(info["max_value"], Decimal("3978"))
        self.assertEqual(info["min_value"], Decimal("3876"))
        self.assertEqual(info["gap"], Decimal("102"))
        self.assertTrue(info["verified"])
        self.assertEqual(Path(info["output"]), self.root / "汇总结果.xlsx")
        self.assertTrue(Path(info["output"]).is_file())
        summary = info["summary"]
        for piece in ("153", "11,781", "3,978", "3,876", "102", "汇总结果.xlsx"):
            self.assertIn(piece, summary)
        self.assertNotIn("private", summary)
        self.assertNotIn(str(self.root), summary)
        self.assertIn("153 行", out)
        self.assertIn("11781", out.replace(",", ""))
        self.assertEqual(digest(self.source), before)

    def test_existing_output_is_not_overwritten_and_source_unchanged(self):
        before = digest(self.source)
        target = self.root / "汇总结果.xlsx"
        target.write_bytes(b"do-not-touch")
        with self.assertRaises(FileExistsError):
            workspace_tools.summarize(
                self.root, "source.xlsx",
                json.dumps({"group": "月份", "amount": "金额", "output": "汇总结果.xlsx"}, ensure_ascii=False),
                Permissions(), "按月汇总生成汇总结果.xlsx", threading.Event())
        self.assertEqual(target.read_bytes(), b"do-not-touch")
        self.assertEqual(digest(self.source), before)

    def test_negative_decimal_and_tied_maximum(self):
        make_source(self.source, [("1月", 10.5, ""), ("1月", -2.25, ""), ("2月", 8.25, ""), ("3月", 4.00, "")])
        info = {}
        workspace_tools.summarize(
            self.root, "source.xlsx", json.dumps({"group": "月份", "amount": "金额"}, ensure_ascii=False),
            Permissions(), "按月汇总", threading.Event(), info=info)
        self.assertEqual(dict(info["items"]), {"1月": Decimal("8.25"), "2月": Decimal("8.25"), "3月": Decimal("4")})
        self.assertEqual(info["total"], Decimal("20.5"))
        self.assertEqual(info["max_groups"], ["1月", "2月"])
        self.assertEqual(info["min_groups"], ["3月"])
        self.assertEqual(info["gap"], Decimal("4.25"))
        self.assertFalse(info["verified"])
        self.assertIsNone(info["output"])
        self.assertIn("1月、2月", info["summary"])
        self.assertIn("4.25", info["summary"])

    def test_cancel_before_write_leaves_no_output_and_no_verified_result(self):
        cancelled = threading.Event()
        cancelled.set()
        info = {}
        with self.assertRaises(InterruptedError):
            workspace_tools.summarize(
                self.root, "source.xlsx",
                json.dumps({"group": "月份", "amount": "金额", "output": "取消.xlsx"}, ensure_ascii=False),
                Permissions(), "按月汇总生成取消.xlsx", cancelled, info=info)
        self.assertFalse((self.root / "取消.xlsx").exists())
        self.assertEqual(info, {})


class FakeOfficeClient:
    base_url = "https://api.deepseek.com"
    model = "deepseek-chat"
    key = "sk-" + "a" * 32

    def __init__(self, output_name):
        self.calls = 0
        self.output_name = output_name

    def chat_tools(self, messages, tools):
        self.calls += 1
        if self.calls == 1:
            arguments = {"action": "group_sum", "name": "input.xlsx",
                         "data": json.dumps({"group": "月份", "amount": "金额", "output": self.output_name},
                                            ensure_ascii=False)}
            return {"content": "", "tool_calls": [{"id": "call-1", "arguments": arguments}],
                    "message": {"role": "assistant", "content": ""}}
        return {"content": f"已按月汇总并生成 {self.output_name}。", "tool_calls": []}


class ResultCardIntegrationTests(unittest.TestCase):
    def setUp(self):
        # 让前一窗口的 Tcl 对象在主线程释放，避免后台读表线程触发析构。
        import gc
        gc.collect()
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
        app.queue = queue.Queue()
        app.busy = False
        app._post = app.queue.put

        def set_busy(busy, text=""):
            app.busy = busy
        app._set_busy = set_busy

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
        self.source = self.root / "source.xlsx"
        make_source(self.source, [(f"{i % 3 + 1}月", i, "private") for i in range(1, 154)])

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
            time.sleep(0.01)
        return predicate()

    def cards(self):
        return [w for w in self.app.agent_chat.winfo_children() if isinstance(w, result_card.ResultCard)]

    def test_result_card_shows_verified_result_actions_and_safe_summary(self):
        app = self.app
        client = FakeOfficeClient("汇总结果.xlsx")
        app.office_root = self.root
        app.office_attachment = office.target(self.root, self.source.name)
        app.agent_input.insert("1.0", "按月汇总生成汇总结果.xlsx")
        with patch.object(ai.DeepSeekClient, "from_store", classmethod(lambda cls, store: client)), \
                patch.object(agent_ui.messagebox, "askyesno", return_value=True), \
                patch("tb_autofill.dialogs.askyesno", return_value=True):
            agent_ui._send(app)
            self.assertTrue(self.pump(lambda: bool(self.cards()) and not app.busy))
        card, = self.cards()
        self.assertTrue(card.verified)
        self.assertTrue(card.file_exists)
        self.assertTrue(card.can_open)
        self.assertEqual(card.summary, card.result["summary"])
        self.assertIn("11781", card.summary.replace(",", ""))
        self.assertNotIn("private", card.summary)
        self.assertNotIn(str(self.root), card.summary)
        self.assertIn("已按月汇总并生成 汇总结果.xlsx。", app.agent_chat.get("1.0", "end"))
        # 单次文件授权已结束
        self.assertIsNone(app.office_root)
        self.assertIsNone(app.office_attachment)

        card.copy_button.invoke()
        self.assertEqual(app.clipboard_get(), card.summary)

        card.use_button.invoke()
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), card.summary)
        self.assertNotIn(str(self.root), app.agent_input.get("1.0", "end-1c"))

        with patch.object(agent_ui.os, "startfile") as startfile:
            card.open_button.invoke()
            startfile.assert_called_once_with(str((self.root / "汇总结果.xlsx").resolve()))
            card.folder_button.invoke()
            self.assertEqual(startfile.call_count, 2)
            self.assertEqual(startfile.call_args[0][0], str(self.root.resolve()))
            (self.root / "汇总结果.xlsx").unlink()
            card.open_button.invoke()
            self.assertEqual(startfile.call_count, 2)
        self.assertIn("文件已不在原位置", app.agent_chat.get("1.0", "end"))

    def test_clear_removes_result_card_and_does_not_reuse_old_result(self):
        app = self.app
        client = FakeOfficeClient("汇总结果.xlsx")
        app.office_root = self.root
        app.office_attachment = office.target(self.root, self.source.name)
        app.agent_input.insert("1.0", "按月汇总生成汇总结果.xlsx")
        with patch.object(ai.DeepSeekClient, "from_store", classmethod(lambda cls, store: client)), \
                patch.object(agent_ui.messagebox, "askyesno", return_value=True), \
                patch("tb_autofill.dialogs.askyesno", return_value=True):
            agent_ui._send(app)
            self.assertTrue(self.pump(lambda: bool(self.cards()) and not app.busy))
        self.assertEqual(len(self.cards()), 1)
        agent_ui._clear(app)
        app.update()
        self.assertEqual(self.cards(), [])
        self.assertEqual(app.agent_chat.get("1.0", "end").strip(), "")
        self.assertEqual(app.agent_input.get("1.0", "end-1c"), "")


if __name__ == "__main__":
    unittest.main()
