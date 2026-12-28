import unittest
from types import SimpleNamespace

from tb_autofill import ai, conversation


class PlatformTests(unittest.TestCase):
    def test_general(self):
        app = SimpleNamespace(store=SimpleNamespace(has_key=True, data={"ai_enabled": True}),
                              loaded_subject=None, rows=[])
        self.assertTrue(conversation.general(app, "你好"))
        app.loaded_subject, app.rows = "甲", [1]
        self.assertFalse(conversation.general(app, "应收有点怪"))
        self.assertTrue(conversation.general(app, "帮我写封信"))
        seen = []
        def send(path, payload):
            seen.append(payload)
            return {"choices": [{"message": {"content": "好呀"}, "finish_reason": "stop"}]}
        client = ai.DeepSeekClient("sk-" + "a"*32, "chosen", transport=send)
        self.assertEqual(client.general_chat(conversation.messages("你好", [], client.key)), "好呀")
        self.assertEqual(seen[0]["model"], "chosen")
        self.assertNotIn("甲", str(seen))

    def test_archive(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tb_autofill.memory_store import Archive
        with TemporaryDirectory() as tmp:
            db = Archive(Path(tmp)/"history.db")
            db.save("a","1","以后回复简短一点","好")
            db.save("a","1","更正，只取期末","好")
            for i in range(10):
                db.save("a","1","测试", "x"*200)
            self.assertIn("只取期末", str(db.context("a","1","继续",1800)))
            self.assertFalse(db.search("b","1"))
            self.assertEqual(len(db.search("a","1","期末")),1)
            db.preference("a","",db.preferences("a")[0][0])
            self.assertFalse(db.preferences("a"))
            self.assertEqual(db.latest("a"),"1")

    def test_permissions(self):
        from tb_autofill.permissions import Permissions
        p = Permissions()
        self.assertTrue(p.allow("create"))
        self.assertFalse(p.allow("move"))
        p.select("只读")
        self.assertFalse(p.allow("create"))
        self.assertFalse(p.allow("script", "test", lambda msg: True))
        p.select("高度自主")
        self.assertTrue(p.allow("move"))
        self.assertFalse(p.allow("remote"))
        self.assertFalse(p.allow("overwrite"))
        self.assertFalse(p.allow("unknown"))

    def test_office(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tb_autofill.permissions import Permissions
        from tb_autofill.workspace_tools import execute
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for ext in ("xlsx","docx","pptx","pdf","txt"):
                name = "发票."+ext
                out = execute(root, Permissions(), None, "create", name, [["发票", 123]])
                self.assertIn("123", out)
                with self.assertRaises(FileExistsError):
                    execute(root, Permissions(), None, "create", name, [["覆盖"]])
            with self.assertRaises(ValueError):
                execute(root, Permissions(), None, "read", "../data.txt")
            with self.assertRaises(PermissionError):
                execute(root, Permissions("只读"), None, "create", "new.txt", [["内容"]])
            self.assertEqual(execute(root, Permissions(), None, "calculate", "2*(2+3)"),"10")
            with self.assertRaises(ValueError):
                execute(root, Permissions(), None, "calculate", "open(1)")
