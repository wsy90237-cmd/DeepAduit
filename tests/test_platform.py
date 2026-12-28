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

    def test_extensions(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from tb_autofill.extensions import Extensions, github
        from tb_autofill.permissions import Permissions
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            db = Extensions(Path(tmp)/"skills.db")
            text = '---\nname: add\n---\n~~~wat\n(module (func (export "run") (param i32) (result i32) local.get 0 i32.const 1 i32.add))\n~~~'
            db.install("local", text)
            asked = []
            def run():
                return db.call("skill_add", "", "[3]", lambda msg: not asked.append(msg), Permissions())
            self.assertEqual(run(),"4")
            run()
            self.assertEqual(len(asked),1)
            db.install("local",text+" changed")
            run()
            self.assertEqual(len(asked),2)
            db.register("test","http://127.0.0.1:8000/mcp")
            with patch("tb_autofill.extensions.mcp_request") as remote:
                with self.assertRaises(PermissionError):
                    db.call("mcp_test","lookup","{}",lambda msg: False,Permissions())
                remote.assert_not_called()
                remote.return_value="confirmed"
                self.assertEqual(db.call("mcp_test","lookup","{}",lambda msg: True,Permissions()),"confirmed")
            with self.assertRaises(ValueError):
                github("https://github.com/test/repo/blob/main/SKILL.md")

    def test_concern(self):
        from tb_autofill.models import LedgerRow
        rows = [LedgerRow("1122","应收账款","应收账款",opening=1,ending=3),
                LedgerRow("112201","甲","应收账款/甲",opening=1,ending=3,level=2)]
        self.assertIsNone(conversation.concern("不要查应收异常"))
        answer = conversation.investigate(rows, "应收有点怪")
        self.assertIn("112201", answer)
        self.assertIn("+2.00", answer)
        self.assertIn("无法判断", answer)

    def test_browser_guard(self):
        from tb_autofill import computer
        from tb_autofill.permissions import Permissions
        self.assertEqual(computer.public_url("https://example.com"), "example.com")
        for url in ("file:///secret", "https://127.0.0.1", "https://a:b@example.com/"):
            with self.assertRaises(ValueError):
                computer.public_url(url)
        with self.assertRaises(PermissionError):
            computer.web("web","https://example.com","",Permissions(),lambda msg: False)

    def test_office_loop_previews_before_upload(self):
        from threading import Event
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from tb_autofill.permissions import Permissions
        from tb_autofill.workspace_tools import run
        calls = []
        class Client:
            base_url, model = "https://model.invalid", "demo"
            def chat_tools(self, messages, tools):
                calls.append(len(messages))
                return {"message":{"role":"assistant"}, "tool_calls":[
                    {"id":"1","arguments":{"action":"read","name":"note.txt"}}]}
        with TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            (path/"note.txt").write_text("synthetic",encoding="utf8")
            result = run(Client(),[{}],path,Permissions(),lambda msg: False,Event())
            self.assertEqual(calls,[1])
            self.assertIn("未发送", result)

    def test_draft_follows_user_corrections(self):
        history = [{"role":"user", "content":"帮我写微信催客户发流水"}]
        self.assertTrue(conversation.drafting("再短一点", history))
        self.assertFalse(conversation.drafting("今天吃什么", history))
        self.assertIn("材料时间范围", conversation.messages("再短一点", history, "")[0]["content"])

    def test_recent_scope_and_numeric_excel(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from openpyxl import load_workbook
        from tb_autofill import memory_store, office
        with TemporaryDirectory() as tmp:
            db = memory_store.Archive(Path(tmp)/"chat.db")
            db.save("general", "1", "甲", "ok")
            db.save("general", "2", "乙", "ok")
            db.save("general", "1", "继续", "ok")
            db.save("project", "3", "客户数据", "ok")
            self.assertEqual(db.recent("general"), [("1", "甲"), ("2", "乙")])
            path = Path(tmp)/"汇总.xlsx"
            office.create(path, [["编号", "金额"], ["001", "400"], ["002", "1,250.32"]])
            book = load_workbook(path)
            try:
                self.assertEqual(list(book.active.values)[1:], [("001",400),("002",1250.32)])
            finally:
                book.close()
