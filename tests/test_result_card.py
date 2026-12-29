"""结果卡组件测试：核对状态、文件存在性、回调注入、复制摘要与窄宽度布局。"""

import tempfile
import time
import tkinter as tk
import unittest
from decimal import Decimal
from pathlib import Path

from tb_autofill import result_card, theme


def _texts(widget):
    found = []
    if isinstance(widget, tk.Label):
        found.append(str(widget.cget("text")))
    if isinstance(widget, tk.Canvas):
        for item in widget.find_all():
            if widget.type(item) == "text":
                found.append(str(widget.itemcget(item, "text")))
    for child in widget.winfo_children():
        found.extend(_texts(child))
    return found


def _descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from _descendants(child)


class ResultCardTests(unittest.TestCase):
    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk 不可用：{exc}")
        self.addCleanup(self._destroy_root)
        self.root.withdraw()
        theme.install(self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.output = self.tmp / "按月汇总结果.xlsx"
        self.output.write_bytes(b"synthetic")

    def _destroy_root(self):
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def _result(self, **overrides):
        data = {
            "sheet": "销售明细",
            "rows": 153,
            "groups": 3,
            "total": "11781.00",
            "group_column": "月份",
            "amount_column": "金额",
            "verified": True,
            "output": str(self.output),
            "items": [("1月", "3978.00"), ("2月", "4102.50"), ("3月", "3700.50")],
            "summary": "销售明细按月汇总：有效 153 行，3 组，金额合计 11781.00，已回读核对。",
        }
        data.update(overrides)
        return data

    def _show(self, result, width=460, height=640, **callbacks):
        window = tk.Toplevel(self.root)
        self.addCleanup(self._destroy_window, window)
        window.overrideredirect(True)
        try:
            window.attributes("-alpha", 0.0)
        except tk.TclError:
            pass
        window.geometry(f"{width}x{height}+-3000+-3000")
        holder = tk.Frame(window, bg=theme.PAPER)
        holder.pack(fill="both", expand=True)
        card = result_card.ResultCard(holder, result, **callbacks)
        card.pack(fill="x", padx=12, pady=12)
        window.update()
        return card, window

    def _destroy_window(self, window):
        try:
            window.destroy()
        except tk.TclError:
            pass

    def test_verified_existing_file_shows_status_file_and_actions(self):
        opened, folders = [], []
        card, _ = self._show(self._result(total=Decimal("11781.00")),
                             on_open=opened.append, on_folder=folders.append)
        texts = _texts(card)
        self.assertIn("已回读核对", texts)
        self.assertNotIn("未核对 · 仅预览", texts)
        self.assertIn("销售明细", texts)
        self.assertIn("153 行", texts)
        self.assertIn("3 组", texts)
        self.assertIn("11,781.00", texts)
        self.assertIn("按月汇总结果.xlsx", texts)
        self.assertNotIn(str(self.tmp), " ".join(texts))
        self.assertTrue(card.can_open)
        self.assertTrue(card.open_button._enabled)
        self.assertTrue(card.folder_button._enabled)

        card.open_button.invoke()
        card.folder_button.invoke()
        self.assertEqual(opened, [str(self.output.resolve())])
        self.assertEqual(folders, [str(self.output.resolve())])

    def test_unverified_is_never_shown_as_success(self):
        for verified in (False, None):
            with self.subTest(verified=verified):
                opened = []
                result = self._result(verified=verified)
                if verified is None:
                    result.pop("verified")
                card, window = self._show(result, on_open=opened.append, on_folder=opened.append)
                texts = _texts(card)
                self.assertIn("未核对 · 仅预览", texts)
                self.assertNotIn("已回读核对", texts)
                self.assertIn("仅预览：结果尚未回读核对，不提供打开文件。", texts)
                self.assertFalse(card.can_open)
                self.assertFalse(card.open_button._enabled)
                self.assertFalse(card.folder_button._enabled)
                card.open_button.invoke()
                card.folder_button.invoke()
                self.assertEqual(opened, [])
                window.destroy()

    def test_missing_or_absent_output_disables_open(self):
        missing = self.tmp / "已删除的结果.xlsx"
        opened = []
        card, _ = self._show(self._result(output=str(missing)),
                             on_open=opened.append, on_folder=opened.append)
        texts = _texts(card)
        self.assertIn("文件已不在原位置", texts)
        self.assertNotIn("已删除的结果.xlsx", " ".join(texts))
        self.assertTrue(card.verified)
        self.assertFalse(card.file_exists)
        self.assertFalse(card.can_open)
        self.assertFalse(card.open_button._enabled)
        self.assertFalse(card.folder_button._enabled)
        card.open_button.invoke()
        card.folder_button.invoke()
        self.assertEqual(opened, [])

        card2, _ = self._show(self._result(output=None),
                              on_open=opened.append, on_folder=opened.append)
        texts2 = _texts(card2)
        self.assertIn("未生成结果文件", texts2)
        self.assertIn("未生成结果文件，不提供打开。", texts2)
        self.assertFalse(card2.can_open)
        self.assertFalse(card2.open_button._enabled)
        self.assertFalse(card2.folder_button._enabled)
        card2.open_button.invoke()
        card2.folder_button.invoke()
        self.assertEqual(opened, [])

        card3, _ = self._show(self._result())
        self.assertFalse(card3.open_button._enabled)
        self.assertFalse(card3.folder_button._enabled)
        card3.open_button.invoke()
        card3.folder_button.invoke()

    def test_copy_passes_exact_summary_and_flashes_without_popup(self):
        copied = []
        card, window = self._show(self._result(), on_copy=copied.append)
        card.COPY_FLASH_MS = 20
        windows_before = len(self.root.winfo_children())
        returned = card.copy_button.invoke()
        self.assertEqual(copied, [card.summary])
        self.assertEqual(returned, card.summary)
        self.assertEqual(copied[0], self._result()["summary"])
        for ui_word in ("打开结果", "打开所在目录", "复制摘要", "带入下一问", "按月汇总 Excel"):
            self.assertNotIn(ui_word, copied[0])
        self.assertEqual(card.copy_button.itemcget("label", "text"), "已复制")
        self.assertEqual(len(self.root.winfo_children()), windows_before)

        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            window.update()
            if card.copy_button.itemcget("label", "text") == "复制摘要":
                break
            time.sleep(0.01)
        self.assertEqual(card.copy_button.itemcget("label", "text"), "复制摘要")

    def test_copy_without_callback_returns_summary(self):
        card, _ = self._show(self._result())
        returned = card.copy_summary()
        self.assertEqual(returned, card.summary)
        try:
            clipboard = card.clipboard_get()
        except tk.TclError:
            clipboard = None
        if clipboard is not None:
            self.assertEqual(clipboard, card.summary)

    def test_use_passes_only_summary(self):
        calls = []

        def on_use(*args, **kwargs):
            calls.append((args, kwargs))

        card, _ = self._show(self._result(), on_use=on_use)
        self.assertTrue(card.use_button._enabled)
        card.use_button.invoke()
        self.assertEqual(calls, [((card.summary,), {})])
        self.assertEqual(calls[0][0][0], self._result()["summary"])

        card2, _ = self._show(self._result(), on_use=None)
        self.assertFalse(card2.use_button._enabled)
        card2.use_button.invoke()

    def test_summary_falls_back_to_fields_without_path_or_details(self):
        result = self._result(total=Decimal("11781.00"))
        result.pop("summary")
        summary = result_card.build_summary(result)
        self.assertIn("销售明细", summary)
        self.assertIn("153", summary)
        self.assertIn("3 组", summary)
        self.assertIn("11,781.00", summary)
        self.assertIn("已回读核对", summary)
        self.assertNotIn(str(self.tmp), summary)
        self.assertNotIn("按月汇总结果.xlsx", summary)
        self.assertNotIn("3978", summary)

        unverified = dict(result, verified=False)
        preview = result_card.build_summary(unverified)
        self.assertIn("未核对", preview)
        self.assertNotIn("已回读核对", preview)

    def test_provided_summary_drops_absolute_output_path(self):
        result = self._result(summary=f"已生成 {self.output}，共 3 组。")
        summary = result_card.build_summary(result)
        self.assertNotIn(str(self.tmp), summary)
        self.assertIn("按月汇总结果.xlsx", summary)

    def test_narrow_width_420_wraps_without_overflow(self):
        long_sheet = "2026年度各月销售收入及回款明细汇总工作表（合成数据）"
        long_name = "按月汇总结果_" + "很长的文件名" * 8 + ".xlsx"
        path = self.tmp / long_name
        path.write_bytes(b"synthetic")
        result = self._result(output=str(path), sheet=long_sheet)
        card, _ = self._show(result, width=420, height=640)
        self.assertLessEqual(card.winfo_width(), 420)
        card_right = card.winfo_rootx() + card.winfo_width()
        for widget in _descendants(card):
            if not widget.winfo_ismapped():
                continue
            right = widget.winfo_rootx() + widget.winfo_width()
            self.assertLessEqual(right, card_right + 1, f"{widget} 溢出卡片")
        self.assertGreater(int(card.sheet_label.cget("wraplength")), 0)
        self.assertLessEqual(int(card.sheet_label.cget("wraplength")), int(card.winfo_width()))
        self.assertGreater(card.sheet_label.winfo_height(), 0)
        self.assertEqual(card.file_label.cget("text"), long_name)


if __name__ == "__main__":
    unittest.main()
