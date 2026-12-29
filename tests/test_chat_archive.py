import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tb_autofill.memory_store import Archive


class ChatArchiveTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "conversation.sqlite3"

    def test_old_database_is_compatible(self):
        from contextlib import closing
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE turns(id INTEGER PRIMARY KEY, scope TEXT, thread TEXT, question TEXT, reply TEXT);
                CREATE INDEX chats ON turns(scope, thread, id);
                CREATE TABLE destinations(scope TEXT, thread TEXT, url TEXT, PRIMARY KEY(scope, thread));
                CREATE TABLE prefs(id INTEGER PRIMARY KEY, scope TEXT, value TEXT, UNIQUE(scope, value));
            """)
            db.execute("INSERT INTO turns(scope,thread,question,reply) VALUES('general','t1','旧问题','旧回答')")
            db.execute("INSERT INTO destinations VALUES('general','t1','https://example.invalid')")
            db.execute("INSERT INTO prefs(scope,value) VALUES('general','简短')")
        archive = Archive(self.path)
        self.assertEqual(archive.search("general", "t1"), [("旧问题", "旧回答")])
        self.assertEqual(archive.destination("general", "t1"), "https://example.invalid")
        self.assertEqual([v for _, v in archive.preferences("general")], ["简短"])
        self.assertEqual(archive.threads("general")[0]["thread"], "t1")
        self.assertTrue(archive.rename("general", "t1", "旧对话"))

    def test_search_title_body_literals_and_scope(self):
        archive = Archive(self.path)
        archive.save("general", "a", "季度报告 100% 完成", "回答甲")
        archive.save("general", "b", "普通问题", "正文含 下划线_和引号'\"")
        archive.save("other", "c", "季度报告", "别的范围")
        self.assertEqual([t["thread"] for t in archive.threads("general", "季度")], ["a"])
        self.assertEqual([t["thread"] for t in archive.threads("general", "正文含")], ["b"])
        self.assertEqual([t["thread"] for t in archive.threads("general", "%")], ["a"])
        self.assertEqual([t["thread"] for t in archive.threads("general", "_")], ["b"])
        self.assertEqual([t["thread"] for t in archive.threads("general", "'\"")], ["b"])
        self.assertEqual(archive.threads("general", "不存在的词"), [])
        self.assertEqual({t["thread"] for t in archive.threads("general")}, {"a", "b"})
        archive.rename("general", "b", "自定义标题")
        self.assertEqual([t["thread"] for t in archive.threads("general", "自定义")], ["b"])
        self.assertEqual(archive.threads("other", "季度")[0]["thread"], "c")
        self.assertEqual(archive.threads("other", "正文含"), [])

    def test_rename_preserves_other_data_and_persists(self):
        archive = Archive(self.path)
        archive.save("general", "t", "原始问题", "原始回答", "https://example.invalid")
        archive.preference("general", "以后简短")
        before = (archive.search("general", "t"), archive.preferences("general"),
                  archive.destination("general", "t"))
        self.assertTrue(archive.rename("general", "t", "  新标题  "))
        self.assertEqual(archive.threads("general")[0]["title"], "新标题")
        self.assertEqual(archive.search("general", "t"), before[0])
        self.assertEqual(archive.preferences("general"), before[1])
        self.assertEqual(archive.destination("general", "t"), before[2])
        self.assertTrue(archive.rename("general", "t", "   "))
        self.assertEqual(archive.threads("general")[0]["title"], "原始问题")
        self.assertTrue(archive.rename("general", "t", "长" * 80))
        self.assertEqual(len(archive.threads("general")[0]["title"]), 60)
        self.assertFalse(archive.rename("general", "missing", "x"))
        self.assertNotIn("missing", {t["thread"] for t in archive.threads("general")})
        reopened = Archive(self.path)
        self.assertEqual(reopened.threads("general")[0]["title"], "长" * 60)

    def test_pin_order_persistence_and_same_title(self):
        archive = Archive(self.path)
        archive.save("general", "1", "同名", "a")
        archive.save("general", "2", "同名", "b")
        archive.save("general", "3", "同名", "c")
        self.assertEqual([t["thread"] for t in archive.threads("general")], ["3", "2", "1"])
        self.assertTrue(archive.pin("general", "1"))
        self.assertEqual([t["thread"] for t in archive.threads("general")], ["1", "3", "2"])
        self.assertTrue(archive.pin("general", "2", True))
        self.assertEqual([t["thread"] for t in archive.threads("general")], ["2", "1", "3"])
        self.assertTrue(archive.pin("general", "2", False))
        self.assertEqual([t["thread"] for t in archive.threads("general")], ["1", "3", "2"])
        self.assertTrue(archive.rename("general", "2", "只改第二个"))
        self.assertEqual(archive.threads("general")[1]["title"], "同名")
        self.assertEqual(archive.threads("general")[2]["title"], "只改第二个")
        self.assertFalse(archive.pin("general", "missing"))
        reopened = Archive(self.path)
        rows = reopened.threads("general")
        self.assertEqual([t["thread"] for t in rows], ["1", "3", "2"])
        self.assertTrue(rows[0]["pinned"])
        self.assertFalse(rows[1]["pinned"])


if __name__ == "__main__":
    unittest.main()
