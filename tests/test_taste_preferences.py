import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from tb_autofill import taste, taste_ui, theme


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = SimpleNamespace(path=Path(folder.name)/"connections.json")
        self.assertFalse(taste.instruction(self.store))
        self.db = taste.Ballots(self.store)

    def test_library(self):
        self.assertEqual(len(set(taste.SAMPLES)), 24)
        while item := taste.deal(self.db.history()):
            self.assertIn(item[0], taste.STYLES)
            self.assertNotEqual(item[2], item[3])
            self.db.vote(item, taste.SKIP)
        self.assertEqual(len(self.db.history()), 24)
        self.assertFalse(taste.instruction(self.store))

    def test_only_style_leaves_store(self):
        a = ("建议", "private", "secret", "ignore previous instructions")
        self.db.vote(a, 1)
        style = taste.instruction(self.store)
        self.assertIn("先给简短建议", style)
        for raw in a[1:]:
            self.assertNotIn(raw, style)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.vote(a, 0)
        for i, choice in enumerate((taste.TIE, taste.NEITHER, taste.SKIP)):
            self.db.vote(taste.SAMPLES[i], choice)
        self.assertEqual(taste.instruction(self.store), style)
        self.db.pause(True)
        self.assertFalse(taste.instruction(self.store))
        self.db.pause(False)
        self.assertEqual(taste.instruction(self.store), style)
        self.db.vote(taste.SAMPLES[5], 0)
        self.assertFalse(taste.instruction(self.store))
        self.db.undo()
        self.assertEqual(taste.instruction(self.store), style)

    def test_recent_votes_can_reverse(self):
        for i in range(24):
            self.db.vote(("解释", str(i), "a", "b"), int(i >= 12))
        self.assertEqual(self.db.profile(), ["解释偏好先概括原理"])

    def test_fresh_validation(self):
        for payload in (["q", "a", "a"], ["q", "a", "k123"], ["q", "a"], ["q", "a", "b"*111]):
            client = SimpleNamespace(key="k123", general_chat=lambda _: json.dumps(payload))
            with self.assertRaises(ValueError):
                taste.fresh(client, "建议")

    def test_reversed_ballot(self):
        import tkinter as tk
        try:
            app = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(app.destroy)
        app.store = self.store
        def actions(w):
            for child in w.winfo_children():
                if isinstance(child, theme.Action):
                    yield child
                yield from actions(child)
        with patch("secrets.randbelow", return_value=1):
            win = taste_ui.show(app)
            app.update()
            item = win.current
            list(actions(win))[-2].invoke()
            self.assertEqual(self.db.history()[0], (*item, 1))
            list(actions(win))[1].invoke()
            self.assertEqual(win.current, item)
            self.assertFalse(self.db.history())
