from pathlib import Path
from tempfile import TemporaryDirectory
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from tb_autofill import excel_source, excel_ui

try:
    from test_excel_source import save_sheet, synthetic_pair
except ImportError:
    from tests.test_excel_source import save_sheet, synthetic_pair


class ExcelReviewWindowTests(unittest.TestCase):
    def setUp(self):
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.withdraw()
        app._context_revision, app.busy, app.loaded_subject = 0, False, None
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        paths = [Path(folder.name) / name for name in ("余额.xlsx", "序时簿.xlsx")]
        self.output = Path(folder.name) / "copy.html"
        balance, journal = synthetic_pair()
        balance.insert(-1, ["1122.01", "合成明细", "", ""] + [0] * 10)
        journal.extend(journal[1][:11] + ["1001", "库存现金", "人民币", amount, amount, None]
                       for amount in (1, -1))
        save_sheet(paths[0], balance)
        save_sheet(paths[1], journal)
        self.source = excel_source.preview(*paths)
        self.loaded = Mock()
        self.dialog = excel_ui.Review(app, self.source, on_loaded=self.loaded)
        app.update_idletasks()

    @patch.object(excel_ui.dialogs, "showwarning")
    def test_missing_name_and_each_unlisted_line_need_review(self, warn):
        dialog = self.dialog
        self.assertEqual(dialog.fields["1122"][0].get(), "")
        dialog.accept_scope.set(True)
        dialog.confirm()
        self.assertIn("1122", warn.call_args.args[1])
        dialog.fields["1122"][0].set("应收账款")
        self.assertFalse(dialog.accept_scope.get())
        dialog.accept_scope.set(True)
        dialog.confirm()
        self.assertEqual(dialog.tabs.select(), str(dialog.unmatched_panel))
        first, second = dialog.differences.get_children()
        self.assertEqual(dialog.differences.set(first, "摘要"), "合成摘要")
        dialog._toggle_line()
        dialog.confirm()
        self.loaded.assert_not_called()
        self.assertEqual(dialog.differences.selection(), (second,))
        dialog._toggle_line()
        dialog._toggle_line()
        dialog.confirm()
        self.loaded.assert_not_called()
        dialog._toggle_line()
        dialog.confirm()
        self.loaded.assert_called_once()

    def test_export_is_independent_of_confirmation(self):
        path = str(self.output)
        with patch.object(excel_ui.filedialog, "asksaveasfilename", side_effect=["", path, path]) as save, \
                patch.object(excel_ui.dialogs, "showwarning") as warn, patch.object(excel_ui.dialogs, "showinfo") as info:
            self.dialog.export_review()
            self.assertFalse(self.output.exists())
            self.assertEqual(save.call_args.kwargs["initialfile"], "账表核对清单-2025.html")
            self.dialog.export_review()
            self.assertIn("库存现金", self.output.read_text("utf8"))
            self.dialog.export_review()
            warn.assert_called_once()
            info.assert_called_once()
        self.assertFalse(self.dialog.reviewed)
        self.assertFalse(self.dialog.accept_scope.get())
        self.loaded.assert_not_called()
