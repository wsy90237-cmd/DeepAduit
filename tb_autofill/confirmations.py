"""从同一已核对快照生成函证草稿与重分类建议，不写回账套。"""
from collections import defaultdict
from calendar import monthrange
from dataclasses import replace
from datetime import date
import re
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import agent_tools, dxn, excel_source, paper_sheets
from .models import AuxiliaryBalanceRow, require_writable

PAIRS = {"应收账款": "预收账款", "预收账款": "应收账款", "预付账款": "应付账款",
         "应付账款": "预付账款", "其他应收款": "其他应付款", "其他应付款": "其他应收款"}


def _party(item, bank):
    if not bank:
        party = paper_sheets.party_label(item)
        if party and item.type_code != "excel":
            return f"{item.code} {party}"
        return party
    if item.type_code == "excel":
        return paper_sheets.excel_bank_label(item)
    return f"{item.code} {item.name}" if "银行" in item.type_name else ""


def _leaf_label(row, bank):
    name = row.name.strip()
    if row.level <= 1 or not name:
        return ""
    if bank:
        return f"末级科目待核 · {row.code} {row.path or name}"
    if re.fullmatch(r"[一-龥A-Za-z0-9（）()·]{2,}(?:有限公司|有限责任公司|分公司|合作社)", name) and not any(
            token in name for token in ("暂估", "待查", "待核", "合计", "汇总", "多家", "其他单位")):
        return f"末级科目待核 · {name}"
    return ""


def _collect(data, roots, allow_leaves):
    groups, missing = defaultdict(list), []
    matched = {(c["account_code"], c["type_code"]) for c in data.auxiliary_checks if c["status"] == "matched"}
    configured = {c["account_code"] for c in data.auxiliary_checks}
    ambiguous = tuple(c["account_code"] for c in data.auxiliary_checks if c["status"] == "ambiguous")
    aux, namespaces = defaultdict(list), defaultdict(set)
    banks = tuple(root.code for root in roots if root.name == "银行存款")
    for v in data.auxiliary:
        aux[v.account_code].append(v)
        namespaces[_party(v, v.account_code.startswith(banks))].add(v.type_code)
    # 仅上层有客商辅助时，按上层核平的客商取数，不再重复取其下业务分类。
    # 上下层都有辅助时，沿用最细一级，避免重复加总。
    ordered = sorted(data.rows, key=lambda row: row.code)
    leaves = [row for pos, row in enumerate(ordered)
              if pos + 1 == len(ordered) or not ordered[pos + 1].code.startswith(row.code)]
    balanced = set()
    for root in roots:
        children = [r for r in leaves if r.code.startswith(root.code)]
        if (all(r.ending is not None and r.direction == root.direction for r in children)
                and sum(r.ending for r in children) == root.ending):
            balanced.add(root.code)
    auxiliary_codes = sorted(aux)
    lowest = {code for i, code in enumerate(auxiliary_codes)
              if i + 1 == len(auxiliary_codes) or not auxiliary_codes[i + 1].startswith(code)}
    selected = {row.code for row in leaves} | lowest
    covered = None
    for row in ordered:
        if row.code not in selected or (covered and row.code.startswith(covered)):
            continue
        covered = row.code
        root = next(r for r in roots if row.code.startswith(r.code))
        bank = root.name == "银行存款"
        items = aux[row.code]
        def unresolved(reason):
            missing.append((row.code, row.path or row.name, row.ending, reason))
        if row.direction not in ("借", "贷") or row.ending is None:
            unresolved("缺少余额或自然方向")
            continue
        if root.code not in balanced:
            unresolved("末级余额与一级科目未核平，需复核")
            continue
        if not items:
            if row.code.startswith(ambiguous):
                unresolved("上级或当前科目核算维度不明确，需核对客商或账户")
                continue
            name = _leaf_label(row, bank) if allow_leaves and row.code not in configured else ""
            if not name:
                unresolved("缺少账户或客商辅助核算，需核对末级名称")
            else:
                groups[bank, name, root.name, row.direction].append(AuxiliaryBalanceRow(
                    row.code, row.name, "leaf", "末级科目", row.code, row.path or row.name,
                    row.direction, ending=row.ending))
            continue
        dimensions = {v.type_code for v in items if _party(v, bank)}
        if len(dimensions) != 1:
            if not dimensions and len({v.type_code for v in items}) == 1:
                missing.extend((row.code, v.name, v.ending, "缺少明确客商或账户，按原明细待核") for v in items)
            else:
                unresolved("存在多个维度，不能重复取数")
            continue
        dim = dimensions.pop()
        items = [v for v in items if v.type_code == dim]
        if ((row.code, dim) not in matched or any(v.ending is None or v.direction != row.direction for v in items)
                or sum(v.ending for v in items) != row.ending):
            unresolved("辅助与账面未核平")
            continue
        for v in items:
            name = _party(v, bank)
            if name:
                if len(namespaces[name]) > 1:
                    name = f"{name}（{v.type_name} / {v.type_code}）"
                groups[bank, name, root.name, row.direction].append(v)
            else:
                missing.append((row.code, v.name, v.ending, "缺少明确客商，保留原始维度"))
    return groups, missing


def _letter(path, subject, cutoff, name, bank, balances):
    from docx import Document
    from docx.shared import Pt
    from docx.oxml.ns import qn
    doc = Document()
    font = doc.styles["Normal"].font
    font.name = "Microsoft YaHei"
    font.size = Pt(11)
    doc.styles["Normal"].element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    doc.add_heading("银行询证函" if bank else "往来询证函", 0)
    doc.add_paragraph("核对草稿  /  未发出  /  账面口径待复核")
    doc.add_paragraph(("银行及账户线索" if bank else "客商档案") + "　" + name)
    doc.add_paragraph(f"致：{'开户行' if bank else '收函单位'}（法定全称待核）")
    doc.add_paragraph(f"因 {subject.name} 财务报表审计需要，请核对截至 {cutoff} 的下列账面余额。"
                      "如有差异，请注明贵方记录及原因，并直接回复受托会计师事务所。")
    if bank:
        doc.add_paragraph("完整账号、币种、受限情况、借款及担保等其他事项待核。本稿仅列存款线索，须按银行要求补全。")
    table = doc.add_table(rows=0, cols=3)
    table.style = "Table Grid"
    for fields in [("本单位科目", "余额方向", "金额（人民币元）"), *balances]:
        for cell, value in zip(table.add_row().cells, fields):
            cell.text = value
    doc.add_paragraph("回函事务所、地址、联系人及联系方式　待补")
    doc.add_paragraph("发函单位签章及日期　____________________")
    doc.add_heading("回函栏", 2)
    doc.add_paragraph("□ 相符　　□ 不符，差异及原因 ____________________")
    doc.add_paragraph("经办人、回函单位签章及日期　____________________")
    doc.save(path)


def _append(sheet, values):
    from openpyxl.cell import Cell
    cells = [Cell(sheet, value=value) for value in values]
    for cell in cells:
        if isinstance(cell.value, str):
            cell.data_type = "s"
        elif isinstance(cell.value, (float, Decimal)):
            cell.number_format = '#,##0.00;[Red]-#,##0.00'
    sheet.append(cells)


def _verify_saved(folder, groups, kinds, subject, cutoff):
    """从辅助余额重算，逐行核对磁盘上的清单、分录和 Word 正文。"""
    from openpyxl import load_workbook
    from xml.etree import ElementTree

    expected, adjustments = defaultdict(list), []
    for (bank, name, account, side), items in sorted(groups.items()):
        amount = sum(v.ending for v in items)
        if ("bank" if bank else "trade") in kinds:
            expected[bank, name].append((account, side, amount))
        if not bank and "reclass" in kinds and amount < 0:
            pair = (account, PAIRS[account])
            adjustments.append((name, account, amount, *(pair if side == "借" else pair[::-1]),
                                abs(amount), subject.name, cutoff))
    if len(list(folder.glob("*.docx"))) != len(expected):
        raise ValueError("询证函数量与来源不一致。")
    index = []
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for i, ((bank, name), entries) in enumerate(expected.items(), 1):
        title = "银行询证函" if bank else "往来询证函"
        filename = f"{i:04d} {title}草稿.docx"
        with ZipFile(folder / filename) as archive:
            body = ElementTree.fromstring(archive.read("word/document.xml")).find(ns + "body")
        paragraphs = ["".join(p.itertext()) for p in body.findall(ns + "p")]
        rows = [tuple("".join(c.itertext()) for c in row.findall(ns + "tc"))
                for row in body.iter(ns + "tr")]
        label = ("银行及账户线索" if bank else "客商档案") + "　" + name
        balances = []
        for account, side, amount in entries:
            index.append((filename, name, account, side, amount, subject.name, cutoff, "待复核，未发送"))
            debit = (side == "借") == (amount >= 0)
            balances.append((account, "借" if debit else "贷", f"{abs(amount):,.2f}"))
        if (paragraphs[:3] != [title, "核对草稿  /  未发出  /  账面口径待复核", label]
                or not any(p.startswith(f"因 {subject.name} 财务报表审计需要，请核对截至 {cutoff} ") for p in paragraphs)
                or rows[1:] != balances):
            raise ValueError(f"{filename} 正文与来源不一致。")

    book = load_workbook(folder / "生成清单.xlsx", read_only=True)
    try:
        for sheet, wanted in [("函证清单", index), ("重分类建议", adjustments)]:
            if sheet == "重分类建议" and "reclass" not in kinds:
                continue
            actual = []
            for row in book[sheet].iter_rows(min_row=2, values_only=True):
                if sheet == "重分类建议":
                    row = row[:6] + row[7:]
                actual.append(tuple(Decimal(str(v)) if isinstance(v, float) else v for v in row))
            if actual != wanted:
                raise ValueError(f"{sheet} 与来源不一致。")
    finally:
        book.close()


def _link_alerts(book, alerts):
    letters, rows = {}, defaultdict(list)
    for filename, name, *_ in list(book["函证清单"].values)[1:]:
        letters[name] = filename
    if "重分类建议" in book:
        for i, (name, *_) in enumerate(list(book["重分类建议"].values)[1:], 2):
            rows[name].append(str(i))
    sheet = book.create_sheet("往来风险复核")
    _append(sheet, ["待核客商", "关联函件", "重分类建议行号", "线索", "日期", "凭证", "依据", "发函或调整前"])
    for item in alerts:
        for name in item["parties"]:
            # 鼎信诺按档案编码区分同名单位，同名时全部列出待核，不合并余额。
            matches = sorted(k for k in letters.keys() | rows.keys() if k == name or k.endswith(" " + name))
            for key in matches or [name]:
                _append(sheet, [key, letters.get(key, "未关联"), "、".join(rows[key]) or "未关联",
                                item["kind"], item["date"], item["voucher"], item["evidence"], item["next_step"]])


def generate(snapshot, destination, kinds, *, data=None, party_alerts=(), current=lambda: True, progress=lambda s: None):
    from openpyxl import Workbook
    if not kinds or not set(kinds) <= {"bank", "trade", "reclass"} or not current():
        raise ValueError("任务或项目范围无效，请重新核对。")
    subject = snapshot.subject
    roots = [r for r in snapshot.rows if r.level == 1 and r.basis == "book" and
             (r.name == "银行存款" and "bank" in kinds or r.name in PAIRS and {"trade", "reclass"} & set(kinds))]
    if not roots:
        raise ValueError("未找到对应的银行存款或往来科目，请核对一级名称。")
    codes = tuple(r.code for r in roots)
    if any(c.startswith(other) for c in codes for other in codes if c != other):
        raise ValueError("函证范围内一级科目编码前缀重叠，请核对科目层级。")
    def in_scope(row):
        return row.code in codes or (row.level > 1 and any(
            row.code.startswith(root.code) and row.path.startswith((root.path or root.name) + "/") for root in roots))

    expected = [r for r in snapshot.rows if in_scope(r)]
    is_excel = isinstance(subject, excel_source.ExcelSubject)
    if data is None:
        data = dxn.read_paper_data(subject, codes, snapshot.install_path, with_journal=False)
    else:
        source = Path(subject.project_path).resolve()
        if not is_excel and source.name.lower() != "data":
            source /= "data"
        if data.source_path and Path(data.source_path).resolve() != source:
            raise ValueError("复用的取数来源与当前项目不一致，请重新读取。")
        scope = {r.code for r in expected}
        data = replace(data, codes=codes, rows=tuple(r for r in data.rows if in_scope(r)),
                       auxiliary=tuple(v for v in data.auxiliary if v.account_code in scope),
                       auxiliary_checks=tuple(c for c in data.auxiliary_checks if c["account_code"] in scope),
                       journal=None)
        if any((v.subject_id and v.subject_id != subject.id) or (v.ledger_id and v.ledger_id != subject.ledger_id)
               or (v.year and v.year != subject.year) or (v.month and v.month != subject.month)
               for v in data.auxiliary):
            raise ValueError("辅助明细的主体、账套或期间不一致，请重新读取。")
    agent_tools._validate_paper_data(snapshot, data, expected)
    groups, missing = _collect(data, roots, allow_leaves=not is_excel)
    cutoff = date(subject.year, subject.month, monthrange(subject.year, subject.month)[1]).isoformat()
    dest = Path(destination).absolute()
    if dest.exists():
        raise FileExistsError("目标已存在，请另存。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    require_writable(dest.parent)
    pending = []
    with TemporaryDirectory(dir=dest.parent, prefix=".letters-") as tmp:
        folder = Path(tmp)/"draft"
        folder.mkdir()
        book = Workbook()
        index = book.active
        index.title = "函证清单"
        _append(index, ["文件", "对象（档案线索）", "科目", "自然方向", "账面期末", "主体", "截止日", "状态"])
        detail = book.create_sheet("来源明细")
        _append(detail, ["对象", "一级科目", "科目编码", "原核算项目", "来源行或项目编码", "自然方向", "期末余额"])
        review = book.create_sheet("待核")
        _append(review, ["科目", "名称或维度", "账面余额", "待核原因"])
        for item in missing:
            _append(review, item)
        if missing:
            pending.append(f"{len(missing)} 项无法唯一识别或核平，见清单的待核页。")
        if "reclass" in kinds:
            total = largest = Decimal(0)
            largest_name = ""
            adj = book.create_sheet("重分类建议")
            _append(adj, ["客商", "原科目", "账面余额", "建议借方", "建议贷方", "借贷各计", "依据及限制", "主体", "截止日"])
        letters = defaultdict(list)
        for (bank, name, account, side), items in sorted(groups.items()):
            balance = sum(v.ending for v in items)
            for v in items:
                _append(detail, [name, account, v.account_code, v.name, v.code, side, v.ending])
            if not bank and balance < 0 and "reclass" in kinds:
                total += -balance
                if -balance > largest:
                    largest, largest_name = -balance, name
                other = PAIRS[account]
                debit, credit = (account, other) if side == "借" else (other, account)
                _append(adj, [name, account, balance, debit, credit, -balance,
                              "同户同科目反向余额，须核对合同、抵销条件及适用列报，未入账", subject.name, cutoff])
            if ("bank" if bank else "trade") in kinds:
                letters[bank, name].append((account, side, balance))
        for i, ((bank, name), entries) in enumerate(letters.items(), 1):
            if not current():
                raise ValueError("项目已切换，未交付。")
            title = "银行询证函" if bank else "往来询证函"
            progress(f"正在生成{title} {i}/{len(letters)}")
            filename = f"{i:04d} {title}草稿.docx"
            balances = []
            for account, side, balance in entries:
                direction = side if balance >= 0 else ("借" if side == "贷" else "贷")
                balances.append((account, direction, f"{abs(balance):,.2f}"))
                _append(index, [filename, name, account, side, balance, subject.name, cutoff, "待复核，未发送"])
            _letter(folder/filename, subject, cutoff, name, bank, balances)
        for bank, kind, label in [(True, "bank", "银行"), (False, "trade", "往来")]:
            if kind in kinds:
                pending.append(f"{label}询证函 {sum(b == bank for b, _ in letters)} 份，收函信息及范围待核。")
        if "reclass" in kinds:
            if total:
                pending.append(f"重分类建议 {adj.max_row - 1} 条，借贷各计 {total:,.2f} 元。"
                               f"最大一笔为 {largest_name}，{largest:,.2f} 元。未调整账面数。")
            else:
                pending.append("已核平且可识别的客商中没有反向余额，未调整账面数。")
        if party_alerts and {"trade", "reclass"} & set(kinds):
            _link_alerts(book, party_alerts)
            pending.append(f"{len(party_alerts)} 条凭证线索涉及往来，请先看生成清单的「往来风险复核」页。")
        for sheet in book:
            sheet.freeze_panes = "B2"
            sheet.auto_filter.ref = sheet.dimensions
            for col in sheet.columns:
                sheet.column_dimensions[col[0].column_letter].width = min(70, max(17, max(len(str(c.value))*2+3 for c in col)))
        book.save(folder/"生成清单.xlsx")
        book.close()
        for path in folder.iterdir():
            with ZipFile(path) as archive:
                if archive.testzip():
                    raise ValueError("草稿校验失败。")
        progress("正在逐份回读函证和清单，核对余额、方向及重分类")
        _verify_saved(folder, groups, kinds, subject, cutoff)
        if not dxn.validate_paper_data_source(data) or not current():
            raise ValueError("项目或来源已变化，请重新复核。")
        folder.rename(dest)
    return dest, len(letters) + int("reclass" in kinds), pending
