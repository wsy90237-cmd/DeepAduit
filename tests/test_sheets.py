import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from tb_autofill import sheets
from tb_autofill.sheets import inspect_workbook, validate_columns


def save(path, sheets_spec):
    book = Workbook()
    book.remove(book.active)
    for name, build in sheets_spec:
        ws = book.create_sheet(name)
        build(ws)
    book.save(path)
    book.close()


def fill(rows):
    def build(ws):
        for row in rows:
            ws.append(row)
    return build


class InspectWorkbookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_two_sheets_same_columns_different_amounts(self):
        path = self.dir / "两表.xlsx"
        save(path, [
            ("左表", fill([["科目", "金额"], ["A", 100], ["B", 50]])),
            ("右表", fill([["科目", "金额"], ["A", 100], ["D", 8]])),
        ])
        info = inspect_workbook(path)
        self.assertEqual(info["sheet_count"], 2)
        self.assertEqual([s["name"] for s in info["sheets"]], ["左表", "右表"])
        self.assertFalse(info["has_hidden_sheet"])
        self.assertFalse(info["has_duplicate_columns"])
        for sheet in info["sheets"]:
            self.assertEqual(sheet["state"], "visible")
            self.assertFalse(sheet["hidden"])
            self.assertEqual(sheet["suggested_header_row"], 1)
            self.assertEqual(sheet["header_row_candidates"], [1])
            self.assertEqual(sheet["header_hint"], "")
            self.assertEqual([c["name"] for c in sheet["columns"]], ["科目", "金额"])
            self.assertEqual([c["duplicate"] for c in sheet["columns"]], [False, False])
            self.assertEqual(sheet["duplicate_columns"], [])
            self.assertEqual(sheet["max_row"], 3)
            self.assertEqual(sheet["max_column"], 2)
            self.assertEqual(sheet["preview"][0], ["科目", "金额"])
        self.assertEqual(info["sheets"][0]["preview"][2], ["B", 50])
        self.assertEqual(info["sheets"][1]["preview"][2], ["D", 8])

    def test_second_row_header_with_merged_title(self):
        path = self.dir / "合并标题.xlsx"

        def build(ws):
            ws["A1"] = "销售明细表"
            ws.merge_cells("A1:C1")
            for column, value in enumerate(["科目", "金额", "备注"], 1):
                ws.cell(row=2, column=column, value=value)
            for column, value in enumerate(["A", 100, "x"], 1):
                ws.cell(row=3, column=column, value=value)

        save(path, [("明细", build)])
        sheet = inspect_workbook(path)["sheets"][0]
        self.assertEqual(sheet["suggested_header_row"], 2)
        self.assertEqual(sheet["header_row_candidates"], [1, 2])
        self.assertTrue(sheet["header_hint"])
        self.assertEqual(sheet["preview"][0], ["销售明细表", None, None])
        self.assertEqual(sheet["preview"][1], ["科目", "金额", "备注"])
        self.assertEqual([c["name"] for c in sheet["columns"]], ["科目", "金额", "备注"])
        self.assertEqual([c["index"] for c in sheet["columns"]], [1, 2, 3])

    def test_hidden_and_very_hidden_sheets_detected(self):
        path = self.dir / "隐藏.xlsx"
        save(path, [
            ("可见", fill([["科目", "金额"], ["A", 1]])),
            ("隐藏", fill([["科目", "金额"], ["B", 2]])),
            ("很深", fill([["科目", "金额"], ["C", 3]])),
        ])
        from openpyxl import load_workbook
        book = load_workbook(path)
        book["隐藏"].sheet_state = "hidden"
        book["很深"].sheet_state = "veryHidden"
        book.save(path)
        book.close()

        info = inspect_workbook(path)
        states = {s["name"]: (s["state"], s["hidden"]) for s in info["sheets"]}
        self.assertEqual(states["可见"], ("visible", False))
        self.assertEqual(states["隐藏"], ("hidden", True))
        self.assertEqual(states["很深"], ("veryHidden", True))
        self.assertTrue(info["has_hidden_sheet"])
        self.assertEqual(info["hidden_sheets"], ["隐藏", "很深"])

    def test_duplicate_columns_flagged(self):
        path = self.dir / "重复列.xlsx"
        save(path, [("表", fill([["科目", "金额", "金额"], ["A", 1, 2]]))])
        info = inspect_workbook(path)
        sheet = info["sheets"][0]
        self.assertEqual([c["name"] for c in sheet["columns"]], ["科目", "金额", "金额"])
        self.assertEqual([c["duplicate"] for c in sheet["columns"]], [False, True, True])
        self.assertEqual(sheet["duplicate_columns"], ["金额"])
        self.assertTrue(info["has_duplicate_columns"])
        self.assertEqual(info["duplicate_columns"], [{"sheet": "表", "name": "金额"}])

    def test_validate_columns_rejects_invalid_selection(self):
        columns = ["科目", "金额", "备注"]
        self.assertEqual(validate_columns(columns, ["金额", "科目"]), ["金额", "科目"])
        self.assertEqual(validate_columns([{"name": "科目"}, {"name": "金额"}], ["科目"]), ["科目"])
        with self.assertRaises(ValueError):
            validate_columns(columns, [])
        with self.assertRaises(ValueError):
            validate_columns(columns, ["不存在"])
        with self.assertRaises(ValueError):
            validate_columns(columns, ["金额", "金额"])
        with self.assertRaises(ValueError):
            validate_columns(columns, "金额")
        with self.assertRaises(ValueError):
            validate_columns([], ["科目"])
        with self.assertRaises(ValueError):
            validate_columns(["科目", "金额", "金额"], ["金额"])
        self.assertEqual(validate_columns(["科目", "金额", "金额"], ["科目"]), ["科目"])

    def test_boundaries(self):
        with self.assertRaises(ValueError):
            inspect_workbook(self.dir / "不存在.xlsx")

        not_xlsx = self.dir / "表.csv"
        not_xlsx.write_text("a,b\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            inspect_workbook(not_xlsx)

        broken = self.dir / "坏文件.xlsx"
        broken.write_bytes(b"not a zip file")
        with self.assertRaises(ValueError):
            inspect_workbook(broken)

        empty = self.dir / "空表.xlsx"
        book = Workbook()
        book.save(empty)
        book.close()
        with self.assertRaises(ValueError):
            inspect_workbook(empty)

        normal = self.dir / "正常.xlsx"
        save(normal, [("表", fill([["科目", "金额"], ["A", 1]]))])
        with patch.object(sheets, "MAX_BYTES", 10):
            with self.assertRaises(ValueError):
                inspect_workbook(normal)

    def test_inspect_does_not_modify_source(self):
        path = self.dir / "只读.xlsx"
        save(path, [("表", fill([["科目", "金额"], ["A", 1]]))])
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        stat = path.stat()
        inspect_workbook(path)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertEqual(path.stat().st_mtime_ns, stat.st_mtime_ns)


if __name__ == "__main__":
    unittest.main()
