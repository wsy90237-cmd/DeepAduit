"""V2-L 任务记录：字段白名单、指纹核对、重启显示、接着办不沿用旧结论。"""

from __future__ import annotations

from datetime import date
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from openpyxl import Workbook

from tb_autofill import tasks


def build_book(path, rows):
    book = Workbook()
    ws = book.active
    ws.title = "订单"
    ws.append(["日期", "订单号", "类型", "金额", "状态"])
    for row in rows:
        ws.append(list(row))
    book.save(path)
    return path


def base_rows():
    return [
        (date(2026, 12, 30), "A", "商品", 100, "已付"),
        (date(2026, 12, 30), "B", "商品", 60, "已付"),
        (date(2026, 12, 30), "C", "退款", 20, "已退"),
        (date(2026, 12, 30), "D", "配送费", 8, "已付"),
        (date(2026, 12, 30), "E", "商品", 50, "未付"),
        (date(2026, 12, 29), "F", "商品", 200, "已付"),
    ]


class TaskRecordTests(unittest.TestCase):
    def test_pending_does_not_persist_source_cells(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as temp:
            store = SimpleNamespace(path=Path(temp) / "settings")
            tasks.save(store, {"pending": [{"row": 5, "reason": "日期", "values": {"电话": "secret"}}]})
            self.assertEqual(tasks.latest(store)["pending"], [{"row": 5, "reason": "日期"}])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.store = SimpleNamespace(path=self.root / "settings.json")

    def test_record_has_all_fields_and_never_stores_path_or_table(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        record = tasks.start(self.store, goal="算一下今天的订单", path=book, day="2026-12-30",
                             day_text="今天", scope="shop:朝阳店")
        saved = tasks.latest(self.store)
        for key in ("item_id", "scope", "goal", "day", "input_fingerprint", "rule_version",
                    "summary", "pending", "next_step", "state"):
            self.assertIn(key, saved)
        self.assertEqual(saved["state"], "started")
        self.assertEqual(saved["rule_version"], tasks.RULE_VERSION)
        raw = tasks.path_for(self.store).read_text(encoding="utf-8")
        self.assertNotIn("朝阳店订单.xlsx", raw)
        self.assertNotIn(str(self.root), raw)
        self.assertNotIn("100", raw)
        self.assertEqual(record["input_fingerprint"], tasks.fingerprint(book))

    def test_fingerprint_verdicts(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        record = tasks.start(self.store, goal="算一下今天的订单", path=book, day="2026-12-30",
                             day_text="今天", scope="shop:朝阳店")
        self.assertEqual(tasks.check(record, book), "same")
        # Rebuilding an XLSX changes ZIP timestamps. Use a byte-identical copy.
        other = self.root / "新店订单.xlsx"
        other.write_bytes(book.read_bytes())
        self.assertEqual(tasks.check(record, other), "same")  # 内容相同即同一指纹
        changed = build_book(self.root / "朝阳店订单.xlsx", base_rows()[:3])
        self.assertEqual(tasks.check(record, changed), "changed")
        self.assertIn("旧结论不再适用", tasks.mismatch_message("changed"))
        book.unlink()
        self.assertEqual(tasks.check(record, book), "missing")
        self.assertIn("重新选择", tasks.mismatch_message("missing"))

    def test_scope_isolates_projects(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        project = SimpleNamespace(loaded_subject="客户甲", rows=[], store=self.store,
                                  template_var=SimpleNamespace(get=lambda: ""),
                                  period_var=SimpleNamespace(get=lambda: ""))
        scope_a = tasks.scope_for(project, book)
        self.assertNotEqual(scope_a, "general")
        other = SimpleNamespace(loaded_subject="客户乙", rows=[], store=self.store,
                                template_var=SimpleNamespace(get=lambda: ""),
                                period_var=SimpleNamespace(get=lambda: ""))
        self.assertNotEqual(scope_a, tasks.scope_for(other, book))
        general = SimpleNamespace(loaded_subject=None, store=self.store)
        self.assertEqual(tasks.scope_for(general, book), "general")

    def test_double_save_is_one_record_and_stable(self):
        book = build_book(self.root / "朝阳店订单.xlsx", base_rows())
        record = tasks.start(self.store, goal="算一下今天的订单", path=book, day="2026-12-30",
                             day_text="今天", scope="shop:朝阳店")
        first = tasks.save(self.store, record | {"summary": "今天净收 148 元"})
        second = tasks.save(self.store, record | {"summary": "今天净收 148 元"})
        data = json.loads(tasks.path_for(self.store).read_text(encoding="utf-8"))
        self.assertEqual(len(data), 1)
        self.assertEqual(first["item_id"], second["item_id"])
        self.assertEqual(data["current"]["summary"], "今天净收 148 元")


if __name__ == "__main__":
    unittest.main()
