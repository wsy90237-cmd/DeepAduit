"""Annual trial summaries stay short without hiding exceptions or discarding evidence."""
from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
from types import SimpleNamespace
import unittest

from tb_autofill import agent_ui
from tb_autofill.models import JournalRow, JournalRows, PaperData, Subject


class TrialConversationTests(unittest.TestCase):
    def test_excel_trial_surfaces_clues_and_keeps_long_notes_in_details(self):
        pending = ["名称待核" * 80, "3 条待核线索，详见《异常线索.html》。"]
        summary = ["先看 · 记-03", "模型复核中断"]
        reply, details = agent_ui._excel_trial_reply("合成企业", 14, pending, summary)
        self.assertIn("3 条待核线索", reply)
        self.assertIn("记-03", reply)
        self.assertIn("模型未完成", reply)
        self.assertNotIn(pending[0], reply)
        self.assertIn(pending[0], "\n".join(details))

    def test_warnings_stay_in_view_and_all_items_are_available(self):
        snapshot = SimpleNamespace(subject=Subject("1", "合成公司", 2025, 12, ""))
        data = PaperData(journal=JournalRows(complete=False))
        reply, details = agent_ui._trial_reply(snapshot, data, 6, ["差异甲", "差异乙", "差异丙"], ["模型复核中断"])
        self.assertIn("6 册", reply)
        self.assertIn("分录未读全", reply)
        self.assertIn("模型未完成", reply)
        self.assertIn("差异甲", reply)
        self.assertIn("差异丙", "".join(details))
        reply, _ = agent_ui._trial_reply(snapshot, PaperData(), 6, [], [])
        self.assertIn("缺少序时账", reply)

    def test_red_lines_surface_with_review_step(self):
        snapshot = SimpleNamespace(subject=Subject("1", "合成公司", 2025, 12, ""))
        data = PaperData(journal=JournalRows([JournalRow(12, "2025-12-15", "记-1", "1", "冲销", "1122", -5)]))
        reply, _ = agent_ui._trial_reply(snapshot, data, 2, [], [])
        self.assertIn("1 条红字分录", reply)
        self.assertIn("审批", reply)

    def test_expand_only_selected_turn(self):
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.agent_chat = chat = tk.Text(app, state="disabled")
        chat.pack()
        with TemporaryDirectory() as tmp:
            (Path(tmp) / "00 底稿总目录与待补资料.xlsx").touch()
            for name in ("第一套", "第二套"):
                agent_ui._show_delivery(app, 3, folder=Path(tmp), details=[name])
        self.assertIn("底稿总目录", [w.cget("text") for w in chat.winfo_children()])
        app.update()
        toggles = [w for w in chat.winfo_children() if "核查过程" in w.cget("text")]
        self.assertEqual(len(toggles), 2)
        self.assertIn("delivery", chat.tag_names(str(toggles[0])))
        first, second = [chat.search(name, "1.0", elide=True) for name in ("第一套", "第二套")]
        self.assertIsNone(chat.bbox(first))
        toggles[0].invoke()
        app.update()
        self.assertIsNotNone(chat.bbox(first))
        self.assertIsNone(chat.bbox(second))
        toggles[0].invoke()
        app.update()
        self.assertIsNone(chat.bbox(first))
        self.assertEqual(chat.cget("state"), "disabled")
