"""两表对账（Decimal 精确比较）与差异导出；只陈述分类事实，不判断错账。"""
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import re
import tempfile

from .sheets import _check_xlsx, validate_columns

CATEGORY_ORDER = ("matched", "amount_diff", "left_only", "right_only",
                  "duplicate", "missing_key", "formula", "invalid")
CATEGORY_LABELS = {
    "matched": "相符",
    "amount_diff": "金额不同",
    "left_only": "仅左",
    "right_only": "仅右",
    "duplicate": "重复",
    "missing_key": "缺键待核",
    "formula": "公式待核",
    "invalid": "金额无法确认",
}
DETAIL_HEADER = ["分类", "键", "左行号", "右行号", "左金额", "右金额",
                 "差额", "左原始值", "右原始值", "说明"]
SUMMARY_HEADER = ["项目", "条数", "左金额合计", "右金额合计", "差额"]
SUMMARY_NOTE = "仅按分类列示两表数据差异事实，不判断为错账；合计不含公式或金额无法确认的行。"
_AMOUNT_RE = re.compile(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


def read_table(path, sheet, header_row=1, columns=None):
    """只读读取指定工作表为行列表：[{"row": 原始行号, "values": {列: 原始值}, "formulas": [列]}]。"""
    from openpyxl import load_workbook

    p = _check_xlsx(path)
    if not isinstance(sheet, str) or not sheet:
        raise ValueError("请指定工作表名称。")
    if type(header_row) is not int or header_row < 1:
        raise ValueError("表头行号应为正整数。")
    try:
        book = load_workbook(p, read_only=True, data_only=False, keep_links=False)
    except Exception:
        raise ValueError("无法读取工作簿，文件可能已损坏。") from None
    try:
        if sheet not in book.sheetnames:
            raise ValueError(f"工作表不存在：{sheet}")
        ws = book[sheet]
        ws.reset_dimensions()
        rows_iter = ws.iter_rows()
        header = None
        for number, cells in enumerate(rows_iter, 1):
            if number == header_row:
                header = [cell.value for cell in cells]
                break
        if header is None:
            raise ValueError("工作表为空或没有表头行。")
        names = ["" if value is None else str(value).strip() for value in header]
        named = [name for name in names if name]
        duplicates = sorted({name for name in named if named.count(name) > 1})
        if duplicates:
            raise ValueError("表头存在重复列名，无法按列名读取：" + "、".join(duplicates))
        selected = named if columns is None else validate_columns(named, columns)
        if not selected:
            raise ValueError("表头没有可选择的列。")
        index = {name: names.index(name) for name in selected}
        result = []
        for number, cells in enumerate(rows_iter, header_row + 1):
            values = {}
            formulas = []
            for name in selected:
                i = index[name]
                cell = cells[i] if i < len(cells) else None
                value = None if cell is None else cell.value
                values[name] = value
                if cell is not None and cell.data_type == "f":
                    formulas.append(name)
            if all(value is None for value in values.values()) and not formulas:
                continue
            result.append({"row": number, "values": values, "formulas": formulas})
        if not result:
            raise ValueError("工作表没有数据行。")
        return result
    finally:
        book.close()


def _key_text(raw):
    """键按字符串比较并保留前导零；空键返回空串。"""
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return str(raw)
    if isinstance(raw, float) and math.isfinite(raw) and raw.is_integer():
        return str(int(raw))
    if isinstance(raw, Decimal) and raw.is_finite() and raw == raw.to_integral_value():
        return str(int(raw))
    return str(raw).strip()


def _parse_amount(raw):
    """金额转 Decimal；空值与无法确认的值均待核，不能替代显式零。"""
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, Decimal):
        return raw if raw.is_finite() else None
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return Decimal(str(raw)) if math.isfinite(raw) else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        if not _AMOUNT_RE.fullmatch(text):
            return None
        return Decimal(text.replace(",", ""))
    return None


def _prepare(rows, key_col, amount_col, side, categories):
    """校验行结构并按单行状态归入待核分类，返回（有效行按键分组, 合计, 未计入合计行数）。"""
    if not isinstance(rows, (list, tuple)):
        raise ValueError("行数据应为列表。")
    valid = {}
    total = Decimal(0)
    excluded = 0
    for item in rows:
        if not isinstance(item, dict) or "row" not in item or "values" not in item:
            raise ValueError("每行需包含原始行号和原始值。")
        row_no = item["row"]
        values = item["values"]
        if type(row_no) is not int or row_no < 1 or not isinstance(values, dict):
            raise ValueError("每行需包含原始行号和原始值。")
        if key_col not in values or amount_col not in values:
            raise ValueError("行缺少键列或金额列：" + (key_col if key_col not in values else amount_col))
        formulas = [col for col in (key_col, amount_col) if col in item.get("formulas", ())]
        raw_key = values[key_col]
        raw_amount = values[amount_col]
        if formulas:
            categories["formula"].append({
                "key": _key_text(raw_key), "side": side, "row": row_no,
                "values": dict(values), "formula_columns": formulas,
                "reason": "公式单元格，未使用缓存值",
            })
            excluded += 1
            continue
        key = _key_text(raw_key)
        amount = _parse_amount(raw_amount)
        if not key:
            categories["missing_key"].append({
                "key": "", "side": side, "row": row_no, "values": dict(values),
                "amount": amount, "reason": "键为空",
            })
            if amount is None:
                excluded += 1
            else:
                total += amount
            continue
        if amount is None:
            categories["invalid"].append({
                "key": key, "side": side, "row": row_no, "values": dict(values),
                "amount": None, "amount_raw": raw_amount, "reason": "金额无法确认",
            })
            excluded += 1
            continue
        total += amount
        valid.setdefault(key, []).append({
            "row": row_no, "values": dict(values), "amount": amount,
        })
    return valid, total, excluded


def reconcile(left_rows, right_rows, left_key, left_amount, right_key, right_amount):
    """两表按键对账；重复键不强行配对，公式与非法金额归待核，不进入相符/金额不同。"""
    for name in (left_key, left_amount, right_key, right_amount):
        if not isinstance(name, str) or not name:
            raise ValueError("请明确指定键列和金额列。")
    if left_key == left_amount or right_key == right_amount:
        raise ValueError("键列和金额列不能是同一列。")

    categories = {name: [] for name in CATEGORY_ORDER}
    left_valid, left_total, left_excluded = _prepare(
        left_rows, left_key, left_amount, "left", categories)
    right_valid, right_total, right_excluded = _prepare(
        right_rows, right_key, right_amount, "right", categories)

    # 键存在但金额待核时，对侧不能误报为“无此键”，也不能只配对其中一行。
    blocked = {row["key"] for row in categories["invalid"] + categories["formula"] if row["key"]}
    keys = list(left_valid)
    keys.extend(key for key in right_valid if key not in left_valid)
    for key in keys:
        left_group = left_valid.get(key, [])
        right_group = right_valid.get(key, [])
        if key in blocked:
            for side, group in (("left", left_group), ("right", right_group)):
                for item in group:
                    categories["invalid"].append({
                        **item, "side": side, "key": key, "amount_raw": item["amount"],
                        "reason": "同键存在待核行，未配对。此行金额已计入本侧合计。",
                    })
            continue
        if len(left_group) > 1 or len(right_group) > 1:
            parts = []
            if len(left_group) > 1:
                parts.append(f"左侧同键 {len(left_group)} 行")
            if len(right_group) > 1:
                parts.append(f"右侧同键 {len(right_group)} 行")
            categories["duplicate"].append({
                "key": key,
                "left_rows": [{"row": x["row"], "values": x["values"], "amount": x["amount"]}
                              for x in left_group],
                "right_rows": [{"row": x["row"], "values": x["values"], "amount": x["amount"]}
                               for x in right_group],
                "reason": "；".join(parts) + "，未配对",
            })
            continue
        if left_group and right_group:
            left, right = left_group[0], right_group[0]
            difference = left["amount"] - right["amount"]
            entry = {
                "key": key, "left_row": left["row"], "right_row": right["row"],
                "left_amount": left["amount"], "right_amount": right["amount"],
                "difference": difference, "left_values": left["values"],
                "right_values": right["values"],
            }
            categories["matched" if difference == 0 else "amount_diff"].append(entry)
        elif left_group:
            left = left_group[0]
            categories["left_only"].append({
                "key": key, "side": "left", "row": left["row"], "values": left["values"],
                "amount": left["amount"], "reason": "右表无此键",
            })
        else:
            right = right_group[0]
            categories["right_only"].append({
                "key": key, "side": "right", "row": right["row"], "values": right["values"],
                "amount": right["amount"], "reason": "左表无此键",
            })

    counts = {name: len(categories[name]) for name in CATEGORY_ORDER}
    counts["left_rows"] = len(left_rows)
    counts["right_rows"] = len(right_rows)
    return {
        "categories": categories,
        "counts": counts,
        "left_total": left_total,
        "right_total": right_total,
        "difference": left_total - right_total,
        "excluded": {"left": left_excluded, "right": right_excluded},
    }


def _dec(value):
    return format(value, "f")


def _text(value):
    return "" if value is None else str(value)


def _values_text(values):
    return json.dumps(values, ensure_ascii=False, default=str)


def _summary_rows(result):
    counts = result["counts"]
    rows = [list(SUMMARY_HEADER)]
    for name in CATEGORY_ORDER:
        rows.append([CATEGORY_LABELS[name], str(counts[name]), "", "", ""])
    rows.append(["左表合计", str(counts["left_rows"]), _dec(result["left_total"]), "", ""])
    rows.append(["右表合计", str(counts["right_rows"]), "", _dec(result["right_total"]), ""])
    rows.append(["差额（左-右）", "", "", "", _dec(result["difference"])])
    rows.append(["说明", SUMMARY_NOTE, "", "", ""])
    return rows


def _detail_rows(result):
    categories = result["categories"]
    rows = [list(DETAIL_HEADER)]

    def add(category, key, left_row="", right_row="", left_amt="", right_amt="",
            diff="", left_vals="", right_vals="", note=""):
        rows.append([CATEGORY_LABELS[category], _text(key), _text(left_row), _text(right_row),
                     left_amt, right_amt, diff, left_vals, right_vals, note])

    for entry in categories["matched"]:
        add("matched", entry["key"], entry["left_row"], entry["right_row"],
            _dec(entry["left_amount"]), _dec(entry["right_amount"]), "",
            _values_text(entry["left_values"]), _values_text(entry["right_values"]))
    for entry in categories["amount_diff"]:
        add("amount_diff", entry["key"], entry["left_row"], entry["right_row"],
            _dec(entry["left_amount"]), _dec(entry["right_amount"]), _dec(entry["difference"]),
            _values_text(entry["left_values"]), _values_text(entry["right_values"]), "金额不同")
    for entry in categories["left_only"]:
        add("left_only", entry["key"], entry["row"], "", _dec(entry["amount"]), "", "",
            _values_text(entry["values"]), "", entry["reason"])
    for entry in categories["right_only"]:
        add("right_only", entry["key"], "", entry["row"], "", _dec(entry["amount"]), "",
            "", _values_text(entry["values"]), entry["reason"])
    for entry in categories["duplicate"]:
        for item in entry["left_rows"]:
            add("duplicate", entry["key"], item["row"], "", _dec(item["amount"]), "", "",
                _values_text(item["values"]), "", entry["reason"])
        for item in entry["right_rows"]:
            add("duplicate", entry["key"], "", item["row"], "", _dec(item["amount"]), "",
                "", _values_text(item["values"]), entry["reason"])
    for entry in categories["missing_key"]:
        amount = "" if entry["amount"] is None else _dec(entry["amount"])
        if entry["side"] == "left":
            add("missing_key", "", entry["row"], "", amount, "", "",
                _values_text(entry["values"]), "", entry["reason"])
        else:
            add("missing_key", "", "", entry["row"], "", amount, "",
                "", _values_text(entry["values"]), entry["reason"])
    for entry in categories["formula"]:
        note = "公式单元格未使用缓存值：" + "、".join(entry["formula_columns"])
        if entry["side"] == "left":
            add("formula", entry["key"], entry["row"], "", "", "", "",
                _values_text(entry["values"]), "", note)
        else:
            add("formula", entry["key"], "", entry["row"], "", "", "",
                "", _values_text(entry["values"]), note)
    for entry in categories["invalid"]:
        note = entry["reason"] if entry["amount"] is not None else "金额无法确认：" + _text(entry["amount_raw"])
        if entry["side"] == "left":
            add("invalid", entry["key"], entry["row"], "", "", "", "",
                _values_text(entry["values"]), "", note)
        else:
            add("invalid", entry["key"], "", entry["row"], "", "", "",
                "", _values_text(entry["values"]), note)
    return rows


def _fill(ws, rows):
    for row_number, row in enumerate(rows, 1):
        for column, value in enumerate(row, 1):
            if value is None or value == "":
                continue
            cell = ws.cell(row=row_number, column=column, value=str(value))
            if cell.data_type == "f":
                cell.data_type = "s"  # 公式样文本必须按文本写入


def _write_workbook(path, summary_rows, detail_rows):
    from openpyxl import Workbook

    book = Workbook()
    summary = book.active
    summary.title = "汇总"
    _fill(summary, summary_rows)
    detail = book.create_sheet("明细")
    _fill(detail, detail_rows)
    book.save(path)
    book.close()


def _matrix(rows):
    width = max((len(row) for row in rows), default=0)
    matrix = [["" if value is None else str(value) for value in row]
              + [""] * (width - len(row)) for row in rows]
    while matrix and not any(matrix[-1]):
        matrix.pop()
    return matrix


def _sheet_matrix(ws):
    return _matrix([list(row) for row in ws.iter_rows(values_only=True)])


def _verify_export(path, summary_rows, detail_rows):
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        if list(book.sheetnames) != ["汇总", "明细"]:
            raise RuntimeError("导出回读核对不一致：工作表名称不符。")
        for name, expected in (("汇总", summary_rows), ("明细", detail_rows)):
            if _sheet_matrix(book[name]) != _matrix(expected):
                raise RuntimeError(f"导出回读核对不一致：{name} 表内容与内存结果不符。")
    finally:
        book.close()


def _target_path(out_dir, basename):
    if (not isinstance(basename, str) or not basename or len(basename) > 80
            or basename != basename.strip(" .")
            or re.search(r'[\\/:*?"<>|\x00-\x1f]', basename)
            or (os.path.isreserved(basename) if hasattr(os.path, "isreserved")
                else Path(basename).is_reserved())):
        raise ValueError("请使用不含路径的普通文件名。")
    out = Path(out_dir)
    if out.exists() and not out.is_dir():
        raise ValueError("导出位置不是目录。")
    out.mkdir(parents=True, exist_ok=True)
    target = out / (basename + ".xlsx")
    if target.exists():
        raise FileExistsError(f"目标文件已存在，未覆盖：{target.name}")
    return target


def export_reconciliation(result, out_dir, basename="对账结果", cancelled=None):
    """导出汇总与明细到一个工作簿；回读核对一致后才落盘，不覆盖已有文件。"""
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("已取消导出。")
    summary_rows = _summary_rows(result)
    detail_rows = _detail_rows(result)
    target = _target_path(out_dir, basename)
    fd, temp_name = tempfile.mkstemp(prefix=".对账-", suffix=".tmp.xlsx", dir=str(target.parent))
    os.close(fd)
    temp = Path(temp_name)
    try:
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("已取消导出。")
        _write_workbook(temp, summary_rows, detail_rows)
        _verify_export(temp, summary_rows, detail_rows)
        if cancelled is not None and cancelled.is_set():
            raise InterruptedError("已取消导出。")
        if target.exists():
            raise FileExistsError(f"目标文件已存在，未覆盖：{target.name}")
        os.rename(temp, target)
    except BaseException:
        try:
            temp.unlink()
        except OSError:
            pass
        raise
    return {
        "path": str(target),
        "sheets": ["汇总", "明细"],
        "summary_rows": len(summary_rows) - 1,
        "detail_rows": len(detail_rows) - 1,
        "counts": dict(result["counts"]),
        "left_total": result["left_total"],
        "right_total": result["right_total"],
        "difference": result["difference"],
        "verified": True,
    }
