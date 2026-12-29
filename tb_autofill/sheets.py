"""本地 xlsx 多工作表检查与列选择（只读，不修改源文件）。"""
from collections import Counter
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .office import MAX_BYTES

PREVIEW_ROWS = 5


def _check_xlsx(path):
    """确认是本地普通 xlsx 文件且大小在限制内。"""
    p = Path(path)
    if not p.exists() or not p.is_file():
        raise ValueError("文件不存在或不是普通文件。")
    if p.suffix.lower() != ".xlsx":
        raise ValueError("仅支持 .xlsx 工作簿。")
    size = p.stat().st_size
    if size == 0:
        raise ValueError("文件为空。")
    if size > MAX_BYTES:
        raise ValueError("文件超过 16 MB。")
    try:
        with ZipFile(p) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_BYTES * 4:
                raise ValueError("文档解压后过大。")
    except (BadZipFile, OSError):
        raise ValueError("文件不是有效的 xlsx 工作簿。") from None
    return p


def _blank(value):
    return value is None or (isinstance(value, str) and not value.strip())


def _header_hint(preview):
    """只看前两行非空值数量判断表头行；read_only 读不到合并单元格元数据。"""
    row1 = preview[0] if preview else []
    row2 = preview[1] if len(preview) > 1 else []
    n1 = sum(1 for v in row1 if not _blank(v))
    n2 = sum(1 for v in row2 if not _blank(v))
    if n1 == 0 and n2 > 0:
        return 2, [1, 2], "第一行为空，第二行可能是表头。"
    if n2 > 0 and n1 == 1 and n2 > 1:
        return 2, [1, 2], "第一行仅有 1 个非空值而第二行有多列，第二行可能是表头（第一行可能是合并标题）。"
    if n1 > 0 and n2 > n1:
        return 2, [1, 2], "第一行非空值少于第二行，第二行可能是表头。"
    return 1, [1], ""


def _columns_at(row):
    named = []
    for index, value in enumerate(row, 1):
        name = "" if value is None else str(value).strip()
        if name:
            named.append((name, index))
    counts = Counter(name for name, _ in named)
    columns = [{"name": name, "index": index, "duplicate": counts[name] > 1}
               for name, index in named]
    duplicates = []
    for name, _ in named:
        if counts[name] > 1 and name not in duplicates:
            duplicates.append(name)
    return columns, duplicates


def inspect_workbook(path):
    """列出工作表、隐藏状态、表头候选、列名与重复列名；不修改源文件。"""
    from openpyxl import load_workbook

    p = _check_xlsx(path)
    try:
        book = load_workbook(p, read_only=True, data_only=False, keep_links=False)
    except Exception:
        raise ValueError("无法读取工作簿，文件可能已损坏。") from None
    try:
        sheets = []
        any_data = False
        for ws in book.worksheets:
            ws.reset_dimensions()
            preview = []
            max_row = 0
            max_col = 0
            for number, cells in enumerate(ws.iter_rows(), 1):
                values = [cell.value for cell in cells]
                while values and _blank(values[-1]):
                    values.pop()
                if values:
                    max_row = number
                    max_col = max(max_col, len(values))
                if number <= PREVIEW_ROWS:
                    preview.append(values)
            if max_row == 0:
                preview = []
            else:
                any_data = True
                preview = [row + [None] * (max_col - len(row)) for row in preview]
            suggested, candidates, hint = _header_hint(preview)
            header = preview[suggested - 1] if len(preview) >= suggested else []
            columns, duplicates = _columns_at(header)
            sheets.append({
                "name": ws.title,
                "state": ws.sheet_state,
                "hidden": ws.sheet_state != "visible",
                "empty": max_row == 0,
                "max_row": max_row,
                "max_column": max_col,
                "preview": preview,
                "header_row_candidates": candidates,
                "suggested_header_row": suggested,
                "header_hint": hint,
                "columns": columns,
                "duplicate_columns": duplicates,
            })
        if not any_data:
            raise ValueError("工作簿为空表，没有可读取的数据。")
        return {
            "sheet_count": len(sheets),
            "sheets": sheets,
            "has_hidden_sheet": any(sheet["hidden"] for sheet in sheets),
            "hidden_sheets": [sheet["name"] for sheet in sheets if sheet["hidden"]],
            "has_duplicate_columns": any(sheet["duplicate_columns"] for sheet in sheets),
            "duplicate_columns": [{"sheet": sheet["name"], "name": name}
                                  for sheet in sheets for name in sheet["duplicate_columns"]],
        }
    finally:
        book.close()


def validate_columns(columns, selected):
    """按名称校验列选择：不默认全选，拒绝重复或不存在（含表头本身重复）的列。"""
    names = []
    for item in columns:
        name = item["name"] if isinstance(item, dict) else item
        if not isinstance(name, str) or not name:
            raise ValueError("列名必须是非空文本。")
        names.append(name)
    if not names:
        raise ValueError("表头没有可选择的列。")
    counts = Counter(names)
    if isinstance(selected, (str, bytes)) or not isinstance(selected, (list, tuple)):
        raise ValueError("请显式提供列名列表，不会默认全选。")
    if not selected:
        raise ValueError("请至少选择一列，不会默认全选。")
    chosen = []
    for name in selected:
        if not isinstance(name, str) or not name:
            raise ValueError("列名必须是非空文本。")
        if name in chosen:
            raise ValueError(f"选择的列名重复：{name}")
        if name not in counts:
            raise ValueError(f"列不存在：{name}")
        if counts[name] > 1:
            raise ValueError(f"列名在表头中重复，不能按名称选择：{name}")
        chosen.append(name)
    return chosen
