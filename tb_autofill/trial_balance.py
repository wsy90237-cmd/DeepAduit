"""无模板时按已确认一级科目生成账面试算平衡表。"""

from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

from . import excel_source, workbook
from .fields import TemplateScan, file_digest
from .models import money, require_writable


def _lines(subject, rows):
    roots = {}
    for row in rows:
        if row.level != 1 or row.basis != "book":
            continue
        if not row.code.strip() or not row.name.strip() or row.code in roots or row.direction not in ("借", "贷"):
            raise ValueError(f"请先核对一级科目编码、名称和方向：{row.code}")
        if (row.subject_id and row.subject_id != subject.id or row.year and row.year != subject.year
                or row.month and row.month != subject.month or row.ledger_id and row.ledger_id != subject.ledger_id):
            raise ValueError("科目来源与当前主体、账套或期间不一致。")
        roots[row.code] = row
    if not roots:
        raise ValueError("缺少已确认的一级账面科目。")
    if isinstance(subject, excel_source.ExcelSubject):
        actual = excel_source.reload_source(subject).ledger(subject)
        if roots != {row.code: row for row in actual if row.level == 1}:
            raise ValueError("一级科目与已确认的企业账表不一致，请重新导入。")
    lines = []
    for code, row in sorted(roots.items()):
        amounts = tuple(map(money, (row.opening, row.debit, row.credit, row.ending)))
        if any(value is None or value != value.quantize(Decimal("0.01")) for value in amounts):
            raise ValueError(f"{code} 账面金额缺失或未精确到分。")
        opening, debit, credit, ending = amounts
        if row.direction == "贷":
            opening, ending = -opening, -ending
        if opening + debit - credit != ending:
            raise ValueError(f"{code} 期初余额与本期发生额不能勾稽至期末。")
        lines.append((code, row.name, max(opening, 0), max(-opening, 0),
                      debit, credit, max(ending, 0), max(-ending, 0)))
    totals = tuple(sum(column) for column in list(zip(*lines))[2:])
    if totals[::2] != totals[1::2]:
        raise ValueError("一级科目借贷合计不平，请先核对账表范围。")
    return lines, totals


def _template(path, subject, lines, *, provisional=False):
    book = Workbook()
    sheet = book.active
    sheet.title = "账面 TB"
    sheet.freeze_panes = "C6"
    sheet.sheet_view.showGridLines = False
    for col in "ABCDEFGH":
        sheet.column_dimensions[col].width = 31 if col == "B" else 19
    title = "账面试算平衡表  ·  本地试跑，科目及方向待复核" if provisional else "账面试算平衡表  ·  草稿"
    for i, label in enumerate((title,
                               f"{subject.name}    {subject.year} 年 {subject.month} 月    单位：人民币元",
                               "余额按一级科目净额分列，发生额保留原借贷方向。未填调整分录及审定数。"), 1):
        sheet.merge_cells(start_row=i, start_column=1, end_row=i, end_column=8)
        cell = sheet.cell(i, 1, label)
        cell.data_type = "s"
        cell.font = Font(name="微软雅黑", bold=i == 1, size=15 if i == 1 else 10, color="175B54")
        sheet.row_dimensions[i].height = 28 if i == 1 else 21
    for col, title in zip((3, 5, 7), ("期初余额", "本期发生额", "期末余额")):
        sheet.merge_cells(start_row=4, start_column=col, end_row=4, end_column=col + 1)
        sheet.cell(4, col, title)
    sheet.append(["科目编码", "科目名称", *(["借方", "贷方"] * 3)])
    for line in lines:
        sheet.append(line)
        for col in (1, 2):
            sheet.cell(sheet.max_row, col).data_type = "s"
    last = sheet.max_row
    sheet.auto_filter.ref = f"A5:H{last}"
    sheet.append([None, "合计", *(f"=ROUND(SUM({c}6:{c}{last}),2)" for c in "CDEFGH")])
    for i, row in enumerate(sheet.iter_rows(min_row=4, max_col=8), 4):
        header = i <= 5
        total = i == last + 1
        color = "175B54" if header else "D6EDE6" if total else "F1F7F5" if i % 2 else "FFFFFF"
        sheet.row_dimensions[i].height = 21
        for cell in row:
            cell.fill = PatternFill("solid", fgColor=color)
            cell.font = Font(name="微软雅黑", size=10, bold=header or total, color="FFFFFF" if header else "173A38")
            if header:
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif cell.column >= 3:
                cell.number_format = '#,##0.00;[Red](#,##0.00);0.00'
    book.save(path)
    book.close()


def generate(path, subject, rows, *, provisional=False):
    output = Path(path).absolute()
    if output.suffix.lower() != ".xlsx" or output.exists():
        raise ValueError("请选择新的 .xlsx 文件，不能覆盖已有文件。")
    lines, totals = _lines(subject, rows)
    output.parent.mkdir(parents=True, exist_ok=True)
    require_writable(output.parent)
    with TemporaryDirectory(prefix=".tb-", dir=output.parent) as folder:
        template = Path(folder) / "base.xlsx"
        result = Path(folder) / "result.xlsx"
        _template(template, subject, lines, provisional=provisional)
        scan = TemplateScan(template, file_digest(template), [], [])
        # 金额已按源编码直接列入。复用 COM 重算和保护区域逐格验证，不另做文字匹配。
        workbook.write_results(scan, [], result, allow_empty=True, source_subject=subject)
        book = load_workbook(result, data_only=True)
        try:
            for i, expected in enumerate([*(line[2:] for line in lines), totals], 6):
                for j, value in enumerate(expected, 3):
                    cell = book.active.cell(i, j)
                    if cell.data_type != "n" or money(cell.value) != value:
                        raise ValueError(f"账面 TB {cell.coordinate} 重算结果未通过回读验证。")
        finally:
            book.close()
        excel_source.verify(subject)
        os.rename(result, output) if os.name == "nt" else os.link(result, output)
    return output
