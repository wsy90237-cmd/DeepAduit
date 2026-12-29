from decimal import Decimal
import hashlib
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from tb_autofill import reconcile as rec
from tb_autofill.reconcile import export_reconciliation, read_table, reconcile


def make_rows(pairs, key="科目", amount="金额", start=2, formulas=None):
    rows = []
    for i, (k, a) in enumerate(pairs):
        row = {"row": start + i, "values": {key: k, amount: a}, "formulas": []}
        if formulas and i in formulas:
            row["formulas"] = list(formulas[i])
        rows.append(row)
    return rows


def run(left, right, key="科目", amount="金额"):
    return reconcile(left, right, key, amount, key, amount)


def save_workbook(path, sheets_spec):
    book = Workbook()
    book.remove(book.active)
    for name, build in sheets_spec:
        ws = book.create_sheet(name)
        build(ws)
    book.save(path)
    book.close()


class ReconcileTest(unittest.TestCase):
    def test_spec_example(self):
        left = make_rows([("A", 100), ("B", 50), ("C", 20)])
        right = make_rows([("A", 100), ("B", 45), ("D", 8)])
        result = run(left, right)
        self.assertEqual(result["counts"], {
            "matched": 1, "amount_diff": 1, "left_only": 1, "right_only": 1,
            "duplicate": 0, "missing_key": 0, "formula": 0, "invalid": 0,
            "left_rows": 3, "right_rows": 3,
        })
        self.assertEqual(result["left_total"], Decimal("170"))
        self.assertEqual(result["right_total"], Decimal("153"))
        self.assertEqual(result["difference"], Decimal("17"))
        self.assertEqual(result["excluded"], {"left": 0, "right": 0})

        matched = result["categories"]["matched"][0]
        self.assertEqual(matched["key"], "A")
        self.assertEqual((matched["left_row"], matched["right_row"]), (2, 2))
        self.assertEqual(matched["left_amount"], Decimal("100"))
        self.assertEqual(matched["right_amount"], Decimal("100"))
        self.assertEqual(matched["difference"], Decimal("0"))
        self.assertEqual(matched["left_values"], {"科目": "A", "金额": 100})
        self.assertEqual(matched["right_values"], {"科目": "A", "金额": 100})

        diff = result["categories"]["amount_diff"][0]
        self.assertEqual(diff["key"], "B")
        self.assertEqual((diff["left_row"], diff["right_row"]), (3, 3))
        self.assertEqual(diff["difference"], Decimal("5"))
        self.assertEqual(diff["left_values"]["金额"], 50)
        self.assertEqual(diff["right_values"]["金额"], 45)

        left_only = result["categories"]["left_only"][0]
        self.assertEqual(left_only["key"], "C")
        self.assertEqual((left_only["side"], left_only["row"]), ("left", 4))
        self.assertEqual(left_only["amount"], Decimal("20"))
        self.assertEqual(left_only["values"], {"科目": "C", "金额": 20})

        right_only = result["categories"]["right_only"][0]
        self.assertEqual(right_only["key"], "D")
        self.assertEqual((right_only["side"], right_only["row"]), ("right", 4))
        self.assertEqual(right_only["amount"], Decimal("8"))
        self.assertEqual(right_only["values"], {"科目": "D", "金额": 8})

    def test_duplicate_keys_not_forced_to_pair(self):
        left = make_rows([("A", 100), ("A", 100), ("B", 10)])
        right = make_rows([("A", 100), ("B", 10), ("X", 1), ("X", 2)])
        result = run(left, right)
        self.assertEqual(result["counts"]["duplicate"], 2)
        self.assertEqual(result["counts"]["matched"], 1)
        self.assertEqual(result["counts"]["amount_diff"], 0)
        self.assertEqual(result["counts"]["left_only"], 0)
        self.assertEqual(result["counts"]["right_only"], 0)
        self.assertEqual(result["left_total"], Decimal("210"))
        self.assertEqual(result["right_total"], Decimal("113"))
        self.assertEqual(result["difference"], Decimal("97"))
        by_key = {entry["key"]: entry for entry in result["categories"]["duplicate"]}
        self.assertEqual([r["row"] for r in by_key["A"]["left_rows"]], [2, 3])
        self.assertEqual([r["row"] for r in by_key["A"]["right_rows"]], [2])
        self.assertIn("未配对", by_key["A"]["reason"])
        self.assertEqual(by_key["X"]["left_rows"], [])
        self.assertEqual([r["row"] for r in by_key["X"]["right_rows"]], [4, 5])
        self.assertEqual(result["categories"]["matched"][0]["key"], "B")

    def test_duplicate_on_both_sides_goes_pending(self):
        left = make_rows([("Y", 1), ("Y", 2), ("Z", 3)])
        right = make_rows([("Y", 3), ("Y", 4), ("Z", 3)])
        result = run(left, right)
        self.assertEqual(result["counts"]["duplicate"], 1)
        self.assertEqual(result["counts"]["matched"], 1)
        entry = result["categories"]["duplicate"][0]
        self.assertEqual([r["row"] for r in entry["left_rows"]], [2, 3])
        self.assertEqual([r["row"] for r in entry["right_rows"]], [2, 3])
        self.assertIn("左侧同键 2 行", entry["reason"])
        self.assertIn("右侧同键 2 行", entry["reason"])

    def test_missing_key_and_blank_amount(self):
        left = make_rows([(None, 10), ("  ", 5), ("E", None), ("F", ""), ("G", None)])
        right = make_rows([("E", 0), ("F", 10), ("G", 0)])
        result = run(left, right)
        self.assertEqual(result["counts"]["missing_key"], 2)
        self.assertEqual([e["row"] for e in result["categories"]["missing_key"]], [2, 3])
        self.assertTrue(all(e["side"] == "left" and e["key"] == "" for e in result["categories"]["missing_key"]))
        self.assertEqual(result["categories"]["missing_key"][0]["values"]["科目"], None)
        # 空金额没有提供零元的证据，对侧的零元和 10 元也应保留待核。
        self.assertEqual(result["counts"]["matched"], 0)
        self.assertEqual(result["counts"]["amount_diff"], 0)
        self.assertEqual(result["counts"]["right_only"], 0)
        self.assertEqual(result["excluded"], {"left": 3, "right": 0})
        self.assertCountEqual([r["key"] for r in result["categories"]["invalid"]], list("EFGEFG"))
        self.assertEqual(result["left_total"], Decimal("15"))
        self.assertEqual(result["right_total"], Decimal("10"))
        self.assertEqual(result["difference"], Decimal("5"))

    def test_missing_keys_never_paired_between_sides(self):
        left = make_rows([("", 10)])
        right = make_rows([("", 10)])
        result = run(left, right)
        self.assertEqual(result["counts"]["missing_key"], 2)
        self.assertEqual(result["counts"]["matched"], 0)
        self.assertEqual({e["side"] for e in result["categories"]["missing_key"]}, {"left", "right"})
        self.assertEqual(result["left_total"], Decimal("10"))
        self.assertEqual(result["right_total"], Decimal("10"))
        self.assertEqual(result["difference"], Decimal("0"))

    def test_negative_decimal_and_thousands_strings(self):
        left = make_rows([("A", "-1,234.56"), ("B", "0.1"), ("C", "0.2"),
                          ("D", 100.5), ("E", "1,000")])
        right = make_rows([("A", -1234.56), ("B", 0.1), ("C", "0.3"),
                           ("D", "100.50"), ("E", "1,000.00")])
        result = run(left, right)
        self.assertEqual([e["key"] for e in result["categories"]["matched"]],
                         ["A", "B", "D", "E"])
        diff = result["categories"]["amount_diff"][0]
        self.assertEqual(diff["key"], "C")
        self.assertEqual(diff["difference"], Decimal("-0.1"))
        self.assertEqual(result["left_total"], Decimal("-133.76"))
        self.assertEqual(result["right_total"], Decimal("-133.66"))
        self.assertEqual(result["difference"], Decimal("-0.10"))

    def test_leading_zero_keys_compared_as_strings(self):
        left = make_rows([("001", 10), ("1", 20), (1001, 30), ("01", 40), (1002, 50)])
        right = make_rows([("001", 10), ("1", 25), ("1001", 30), ("1.0", 5), (1002.0, 50)])
        result = run(left, right)
        self.assertEqual(sorted(e["key"] for e in result["categories"]["matched"]),
                         ["001", "1001", "1002"])
        self.assertEqual(result["categories"]["amount_diff"][0]["key"], "1")
        self.assertEqual(result["categories"]["amount_diff"][0]["difference"], Decimal("-5"))
        self.assertEqual(result["categories"]["left_only"][0]["key"], "01")
        self.assertEqual(result["categories"]["right_only"][0]["key"], "1.0")
        self.assertEqual(result["counts"]["matched"], 3)

    def test_invalid_amount_goes_pending(self):
        left = make_rows([("Z", "abc"), ("K", 5)])
        result = run(left, [])
        self.assertEqual(result["counts"]["invalid"], 1)
        self.assertEqual(result["categories"]["invalid"][0]["row"], 2)
        self.assertEqual(result["categories"]["invalid"][0]["amount_raw"], "abc")
        self.assertEqual(result["categories"]["left_only"][0]["key"], "K")
        self.assertEqual(result["left_total"], Decimal("5"))
        self.assertEqual(result["right_total"], Decimal("0"))
        self.assertEqual(result["excluded"], {"left": 1, "right": 0})

    def test_formula_cells_never_use_cached_value(self):
        rows = make_rows([("A", 100), ("B", 2)])
        rows[1]["values"]["金额"] = "=1+1"
        rows[1]["formulas"] = ["金额"]
        right = make_rows([("A", 100)])
        result = run(rows, right)
        self.assertEqual(result["counts"]["formula"], 1)
        self.assertEqual(result["counts"]["matched"], 1)
        entry = result["categories"]["formula"][0]
        self.assertEqual((entry["side"], entry["row"]), ("left", 3))
        self.assertEqual(entry["formula_columns"], ["金额"])
        self.assertEqual(entry["values"]["金额"], "=1+1")
        self.assertEqual(result["left_total"], Decimal("100"))
        self.assertEqual(result["right_total"], Decimal("100"))
        self.assertEqual(result["excluded"], {"left": 1, "right": 0})

    def test_validation_errors(self):
        rows = make_rows([("A", 1)])
        with self.assertRaises(ValueError):
            reconcile(rows, rows, "科目", "科目", "科目", "金额")
        with self.assertRaises(ValueError):
            reconcile(rows, rows, "", "金额", "科目", "金额")
        with self.assertRaises(ValueError):
            reconcile([{"row": 2, "values": {"科目": "A"}}], rows, "科目", "金额", "科目", "金额")
        with self.assertRaises(ValueError):
            reconcile([{"values": {"科目": "A", "金额": 1}}], rows, "科目", "金额", "科目", "金额")
        with self.assertRaises(ValueError):
            reconcile([{"row": 0, "values": {"科目": "A", "金额": 1}}], rows,
                      "科目", "金额", "科目", "金额")
        with self.assertRaises(ValueError):
            reconcile("bad", rows, "科目", "金额", "科目", "金额")


class ReadTableTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_reads_second_row_header_leading_zero_and_skips_empty_rows(self):
        path = self.dir / "读取.xlsx"

        def build(ws):
            ws["A1"] = "标题"
            ws.merge_cells("A1:C1")
            for column, value in enumerate(["科目", "金额", "备注"], 1):
                ws.cell(row=2, column=column, value=value)
            for column, value in enumerate(["001", 100, "备注1"], 1):
                ws.cell(row=3, column=column, value=value)
            for column, value in enumerate(["002", "-1,234.50", "备注2"], 1):
                ws.cell(row=5, column=column, value=value)

        save_workbook(path, [("明细", build)])
        rows = read_table(path, "明细", header_row=2, columns=["科目", "金额"])
        self.assertEqual([r["row"] for r in rows], [3, 5])
        self.assertEqual(rows[0]["values"], {"科目": "001", "金额": 100})
        self.assertEqual(rows[1]["values"], {"科目": "002", "金额": "-1,234.50"})
        self.assertEqual([r["formulas"] for r in rows], [[], []])

        all_columns = read_table(path, "明细", header_row=2)
        self.assertEqual(all_columns[0]["values"], {"科目": "001", "金额": 100, "备注": "备注1"})

    def test_formula_and_formula_like_text_are_distinguished(self):
        path = self.dir / "公式.xlsx"

        def build(ws):
            for column, value in enumerate(["科目", "金额"], 1):
                ws.cell(row=1, column=column, value=value)
            ws.cell(row=2, column=1, value="A")
            ws.cell(row=2, column=2, value="=1+1")
            text = ws.cell(row=3, column=1, value="=1+1")
            text.data_type = "s"
            ws.cell(row=3, column=2, value=5)

        save_workbook(path, [("表", build)])
        rows = read_table(path, "表", header_row=1)
        self.assertEqual(rows[0]["formulas"], ["金额"])
        self.assertEqual(rows[0]["values"]["金额"], "=1+1")
        self.assertEqual(rows[1]["formulas"], [])
        self.assertEqual(rows[1]["values"]["科目"], "=1+1")

    def test_read_table_errors(self):
        path = self.dir / "错误.xlsx"
        save_workbook(path, [("重复", lambda ws: (
            ws.append(["科目", "金额", "金额"]), ws.append(["A", 1, 2])))])
        with self.assertRaises(ValueError):
            read_table(path, "不存在", header_row=1)
        with self.assertRaises(ValueError):
            read_table(path, "重复", header_row=1)
        with self.assertRaises(ValueError):
            read_table(path, "重复", header_row=1, columns=["不存在"])
        with self.assertRaises(ValueError):
            read_table(path, "重复", header_row=0)
        empty = self.dir / "空.xlsx"
        save_workbook(empty, [("空表", lambda ws: None)])
        with self.assertRaises(ValueError):
            read_table(empty, "空表", header_row=1)
        only_header = self.dir / "只有表头.xlsx"
        save_workbook(only_header, [("表", lambda ws: ws.append(["科目", "金额"]))])
        with self.assertRaises(ValueError):
            read_table(only_header, "表", header_row=1)


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.left = make_rows([("A", 100), ("B", 50), ("C", 20)])
        self.right = make_rows([("A", 100), ("B", 45), ("D", 8)])
        self.result = run(self.left, self.right)

    def leftovers(self, folder):
        return [p.name for p in folder.iterdir() if p.name.startswith(".对账-")]

    def test_export_and_readback_with_sources_unchanged(self):
        source = self.dir / "源.xlsx"
        save_workbook(source, [
            ("左表", lambda ws: [ws.append(r) for r in
                                [["科目", "金额"], ["A", 100], ["B", 50], ["C", 20]]]),
            ("右表", lambda ws: [ws.append(r) for r in
                                [["科目", "金额"], ["A", 100], ["B", 45], ["D", 8]]]),
        ])
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        stat = source.stat()
        left = read_table(source, "左表", header_row=1, columns=["科目", "金额"])
        right = read_table(source, "右表", header_row=1, columns=["科目", "金额"])
        result = run(left, right)
        out = self.dir / "输出"
        exported = export_reconciliation(result, out, basename="对账结果")
        self.assertTrue(exported["verified"])
        self.assertEqual(exported["sheets"], ["汇总", "明细"])
        self.assertEqual(exported["detail_rows"], 4)
        self.assertEqual(exported["left_total"], Decimal("170"))
        self.assertEqual(exported["right_total"], Decimal("153"))
        self.assertEqual(exported["difference"], Decimal("17"))
        target = Path(exported["path"])
        self.assertEqual(target, out / "对账结果.xlsx")
        self.assertTrue(target.is_file())
        self.assertEqual(self.leftovers(out), [])
        self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), before)
        self.assertEqual(source.stat().st_mtime_ns, stat.st_mtime_ns)

        book = load_workbook(target, data_only=False)
        try:
            self.assertEqual(book.sheetnames, ["汇总", "明细"])
            summary = {row[0]: row for row in book["汇总"].iter_rows(values_only=True)}
            self.assertEqual(summary["相符"][1], "1")
            self.assertEqual(summary["金额不同"][1], "1")
            self.assertEqual(summary["仅左"][1], "1")
            self.assertEqual(summary["仅右"][1], "1")
            self.assertEqual(summary["重复"][1], "0")
            self.assertEqual(summary["缺键待核"][1], "0")
            self.assertEqual(summary["左表合计"][2], "170")
            self.assertEqual(summary["右表合计"][3], "153")
            self.assertEqual(summary["差额（左-右）"][4], "17")
            self.assertIn("不判断为错账", summary["说明"][1])
            detail = list(book["明细"].iter_rows(values_only=True))
            self.assertEqual(list(detail[0]), rec.DETAIL_HEADER)
            self.assertEqual(len(detail), 5)
            self.assertEqual([row[0] for row in detail[1:]],
                             ["相符", "金额不同", "仅左", "仅右"])
            for row in book["明细"].iter_rows():
                for cell in row:
                    self.assertNotEqual(cell.data_type, "f")
        finally:
            book.close()

    def test_formula_like_text_exported_as_text(self):
        left = make_rows([("X", 5), ("=1+1", 10)])
        right = make_rows([("X", 5)])
        result = run(left, right)
        out = self.dir / "公式文本"
        exported = export_reconciliation(result, out, basename="公式")
        book = load_workbook(exported["path"], data_only=False)
        try:
            found = []
            for ws in book.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        self.assertNotEqual(cell.data_type, "f")
                        if cell.value == "=1+1":
                            found.append(cell.data_type)
            self.assertTrue(found)
            self.assertTrue(all(t == "s" for t in found))
        finally:
            book.close()

    def test_export_conflict_does_not_overwrite(self):
        out = self.dir / "冲突"
        exported = export_reconciliation(self.result, out, basename="结果")
        target = Path(exported["path"])
        before = target.read_bytes()
        with self.assertRaises(FileExistsError):
            export_reconciliation(self.result, out, basename="结果")
        self.assertEqual(target.read_bytes(), before)
        self.assertEqual(self.leftovers(out), [])

    def test_export_cancelled_before_write(self):
        out = self.dir / "取消"
        event = threading.Event()
        event.set()
        with self.assertRaises(InterruptedError):
            export_reconciliation(self.result, out, basename="取消", cancelled=event)
        self.assertFalse((out / "取消.xlsx").exists())
        self.assertEqual(self.leftovers(out) if out.exists() else [], [])

    def test_export_readback_mismatch_raises_and_cleans_up(self):
        out = self.dir / "回读失败"
        real = rec._write_workbook

        def truncated(path, summary_rows, detail_rows):
            real(path, summary_rows, detail_rows[:-1])

        with patch.object(rec, "_write_workbook", side_effect=truncated):
            with self.assertRaises(RuntimeError):
                export_reconciliation(self.result, out, basename="失败")
        self.assertFalse((out / "失败.xlsx").exists())
        self.assertEqual(self.leftovers(out), [])

    def test_export_write_failure_raises_and_cleans_up(self):
        out = self.dir / "写入失败"
        with patch.object(rec, "_write_workbook", side_effect=OSError("磁盘已满")):
            with self.assertRaises(OSError):
                export_reconciliation(self.result, out, basename="失败")
        self.assertFalse((out / "失败.xlsx").exists())
        self.assertEqual(self.leftovers(out), [])

    def test_export_rejects_bad_basename(self):
        out = self.dir / "名称"
        for name in ("", "../逃逸", "a/b", "a\\b", "名字.", " x"):
            with self.assertRaises(ValueError):
                export_reconciliation(self.result, out, basename=name)
        self.assertEqual(self.leftovers(out) if out.exists() else [], [])


if __name__ == "__main__":
    unittest.main()
