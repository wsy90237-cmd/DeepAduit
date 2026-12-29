import tkinter as tk
import unittest
from tkinter import ttk
from unittest.mock import patch

from tb_autofill import dialogs, theme


class ControlSurfaceTests(unittest.TestCase):
    def test_reinstall_keeps_controls_interactive(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        theme.install(root)
        style = theme.install(root)
        self.assertEqual(style.layout("Accent.TButton")[0][0], "Primary.border")
        combo = ttk.Combobox(root, values=("样例一", "样例二"), state="readonly")
        combo.current(1)
        self.assertEqual(combo.get(), "样例二")
        self.assertTrue(combo.instate(("readonly",)))
        selected = []
        button = ttk.Button(root, style="Accent.TButton", command=lambda: selected.append(True))
        button.invoke()
        button.state(("disabled",))
        button.invoke()
        self.assertEqual(selected, [True])

    def test_dialog_creation_error_does_not_grant_consent(self):
        with patch.object(dialogs, "_MessageBox", side_effect=tk.TclError):
            self.assertFalse(dialogs.askyesno("确认工具范围", "测试"))
            self.assertFalse(dialogs.askokcancel("确认", "测试"))
            self.assertIsNone(dialogs.askyesnocancel("确认", "测试"))
