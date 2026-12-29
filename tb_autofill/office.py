"""Office 工具只接收用户选定目录中的普通文件名。"""
import ast
from decimal import Decimal
import io
import math
import operator
import os
import re
from pathlib import Path
from zipfile import ZipFile

FORMATS = {".xlsx", ".docx", ".pptx", ".pdf", ".txt"}
MAX_BYTES = 16 * 1024 * 1024


def target(root, name):
    if (not isinstance(name, str) or not name or len(name) > 160 or
            re.search(r'[/\\:<>"|?*\x00-\x1f]', name) or name != name.strip(" .") or
            (os.path.isreserved(name) if hasattr(os.path, "isreserved") else Path(name).is_reserved()) or Path(name).suffix.lower() not in FORMATS):
        raise ValueError("请使用工作目录内的普通 Office 文件名。")
    p = root / name
    if root.is_symlink() or root.resolve() != root or p.is_symlink() or p.resolve().parent != root:
        raise ValueError("不允许重定向到其他目录。")
    if p.exists() and (not p.is_file() or p.stat().st_nlink != 1):
        raise ValueError("不支持链接文件。")
    return p


def check_archive(p):
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("文件超过 16 MB。")
    with ZipFile(p) as archive:
        if sum(x.file_size for x in archive.infolist()) > MAX_BYTES * 4:
            raise ValueError("文档解压后过大。")


def columns(path):
    from openpyxl import load_workbook
    check_archive(path)
    book = load_workbook(path, read_only=True, keep_links=False, data_only=True)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        header = next(sheet.iter_rows(max_row=1, values_only=True), ())
        return "活动表首行列名：" + "、".join(str(v) for v in header if v is not None)
    finally:
        book.close()


def group_sum(path, group, amount, cancelled=None):
    """按首行列名聚合当前表全部明细。遇到不能确认的金额就停止。"""
    from openpyxl import load_workbook
    if path.suffix.lower() != ".xlsx" or not group or not amount or group == amount:
        raise ValueError("请指定不同的分组列和金额列。")
    check_archive(path)
    book = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.active
        sheet.reset_dimensions()
        rows = sheet.iter_rows()
        header = [str(c.value or "").strip() for c in next(rows, ())]
        if header.count(group) != 1 or header.count(amount) != 1:
            raise ValueError("请使用首行中唯一的分组列和金额列。")
        g, a = header.index(group), header.index(amount)
        sums = {}
        count = 0
        for i, row in enumerate(rows, 2):
            if cancelled and cancelled.is_set():
                raise InterruptedError
            if not any(c.value is not None for c in row):
                continue
            if len(row) <= max(g, a) or any(row[j].data_type in {"f","e"} for j in (g,a)):
                raise ValueError(f"第 {i} 行缺列、含公式或错误，未生成汇总。")
            label = str(row[g].value if row[g].value is not None else "").strip()
            if not label or re.search(r"合计|小计|总计", label):
                raise ValueError(f"第 {i} 行分组为空或疑似合计行，请先核对。")
            value = str(row[a].value).strip()
            if not re.fullmatch(r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value):
                raise ValueError(f"第 {i} 行金额无法确认。")
            number = Decimal(value.replace(",", ""))
            sums[label] = sums.get(label, Decimal(0)) + number
            count += 1
        if not count:
            raise ValueError("没有可汇总的明细行。")
        if len(sums) > 499 or any(len(v.as_tuple().digits) > 15 for v in sums.values()):
            raise ValueError("分组过多或结果超出 Excel 有效精度。")
        return sheet.title, count, sums
    finally:
        book.close()


def read(p):
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("文件超过 16 MB。")
    ext = p.suffix.lower()
    if ext == ".txt":
        return p.read_text(encoding="utf-8-sig")[:6000]
    if ext == ".pdf":
        from pypdf import PdfReader
        return "\n".join(page.extract_text() or "" for page in PdfReader(p).pages[:12])[:6000]
    check_archive(p)
    if ext == ".xlsx":
        from openpyxl import load_workbook
        book = load_workbook(p, data_only=True, read_only=True, keep_links=False)
        try:
            body = "\n".join("\t".join("" if v is None else str(v) for v in row)
                             for row in book.active.iter_rows(max_row=min(book.active.max_row or 100, 100),
                                                             max_col=min(book.active.max_column or 20, 20),
                                                             values_only=True))
            limited = (book.active.max_row or 101) > 100 or (book.active.max_column or 21) > 20 or len(body) > 5900
            return ("【仅节选，不能作为全表汇总依据。请用 group_sum】\n" if limited else "") + body[:5900]
        finally:
            book.close()
    if ext == ".docx":
        from docx import Document
        return "\n".join(x.text for x in Document(p).paragraphs)[:6000]
    from pptx import Presentation
    return "\n".join(s.text for page in Presentation(p).slides for s in page.shapes if s.has_text_frame)[:6000]


def create(p, rows):
    if not isinstance(rows, list) or not 0 < len(rows) <= 500 or any(
            not isinstance(row, list) or not row or len(row) > 50 or
            any(type(v) not in (str, float, int) for v in row) for row in rows):
        raise ValueError("内容应为非空二维表格。")
    lines = ["  ".join(map(str, row)) for row in rows]
    stream = io.BytesIO()
    ext = p.suffix.lower()
    if ext == ".xlsx":
        from openpyxl import Workbook
        book = Workbook()
        amounts = {i for i, title in enumerate(rows[0])
                   if re.search("金额|合计|余额|收入|支出|费用|总额|单价|数量|税额|成本|销售额", str(title))}
        for row in rows:
            book.active.append([float(v.replace(",", "")) if i in amounts and isinstance(v, str)
                                and re.fullmatch(r"-?(?:\d{1,13}|\d{1,3}(?:,\d{3}){1,3})(?:\.\d{1,2})?", v)
                                else v for i, v in enumerate(row)])
        for row in book.active:
            for cell in row:
                if cell.data_type == "f":
                    cell.data_type = "s"
        book.save(stream)
    elif ext == ".docx":
        from docx import Document
        doc = Document()
        for line in lines:
            doc.add_paragraph(line)
        doc.save(stream)
    elif ext == ".pptx":
        from pptx import Presentation
        slides = Presentation()
        for row in rows:
            page = slides.slides.add_slide(slides.slide_layouts[1])
            page.shapes.title.text = str(row[0])
            page.placeholders[1].text = "\n".join(map(str, row[1:]))
        slides.save(stream)
    elif ext == ".pdf":
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        import textwrap
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        canvas = Canvas(stream, pagesize=(595, 842))
        y = 790
        for line in lines:
            for part in textwrap.wrap(line, 40):
                if y < 50:
                    canvas.showPage()
                    y = 790
                canvas.setFont("STSong-Light", 12)
                canvas.drawString(45, y, part)
                y -= 20
        canvas.save()
    else:
        stream.write("\n".join(lines).encode("utf8"))
    with p.open("xb") as f:
        f.write(stream.getvalue())
    return read(p)


def calculate(code):
    """解释纯算术表达式，不启动 shell 或执行任意 Python。"""
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Mod: operator.mod}

    def evaluate(node):
        if isinstance(node, ast.Constant) and type(node.value) in (float, int):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -evaluate(node.operand)
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](evaluate(node.left), evaluate(node.right))
        raise ValueError("仅允许数值和四则运算。")

    if len(code) > 400:
        raise ValueError("表达式太长。")
    result = evaluate(ast.parse(code, mode="eval").body)
    if not math.isfinite(result):
        raise ValueError("结果超出范围。")
    return result
