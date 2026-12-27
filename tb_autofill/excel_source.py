"""企业全年末级科目余额表，可附已过账凭证序时簿（只读）。"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re

from .models import AuxiliaryBalanceRow, JournalRow, JournalRows, LedgerRow, PaperData, Subject, money


BALANCE_HEADER = ("科目代码", "科目名称", "核算项目", "", "年初余额", "", "期初余额", "",
                  "本期发生额", "", "本年累计", "", "期末余额", "")
JOURNAL_HEADER = ("公司", "记账日期", "期间", "凭证类型", "凭证号", "状态", "制单", "审核", "出纳",
                  "过账", "摘要", "科目编码", "科目名称", "币别", "原币金额", "借方", "贷方")
SOURCE_TABLES = ("excel_balance", "excel_journal")

# 来源中的一级名称与已知编码一致才直接采用。没有原始名称时只用作待核建议。
_ROOT_HINTS = {
    "1001": "库存现金", "1002": "银行存款", "1012": "其他货币资金", "1121": "应收票据",
    "1122": "应收账款", "1123": "预付账款", "1221": "其他应收款", "1231": "坏账准备",
    "1403": "原材料", "1405": "库存商品", "1601": "固定资产", "1602": "累计折旧",
    "1604": "在建工程", "1701": "无形资产", "1702": "累计摊销", "1801": "长期待摊费用",
    "2001": "短期借款", "2201": "应付票据", "2202": "应付账款", "2203": "预收账款",
    "2211": "应付职工薪酬", "2221": "应交税费", "2241": "其他应付款", "2501": "长期借款",
    "4001": "实收资本", "4002": "资本公积", "4104": "利润分配", "5001": "生产成本",
    "5101": "制造费用", "6001": "主营业务收入", "6051": "其他业务收入", "6301": "营业外收入",
    "6401": "主营业务成本", "6402": "其他业务成本", "6403": "税金及附加",
    "6601": "销售费用", "6602": "管理费用", "6603": "财务费用", "6711": "营业外支出", "6801": "所得税费用",
    "1101": "交易性金融资产", "1131": "应收股利", "1132": "应收利息", "1401": "材料采购",
    "1402": "在途物资", "1406": "发出商品", "1408": "委托加工物资", "1411": "周转材料",
    "1471": "存货跌价准备", "1511": "长期股权投资", "1603": "固定资产减值准备", "1606": "固定资产清理",
    "1703": "无形资产减值准备", "1811": "递延所得税资产", "1901": "待处理财产损溢",
    "2204": "合同负债", "2231": "应付利息", "2232": "应付股利", "2401": "递延收益",
    "2701": "长期应付款", "2801": "预计负债", "2901": "递延所得税负债",
    "4101": "盈余公积", "4103": "本年利润", "6101": "公允价值变动损益", "6111": "投资收益",
    "6115": "资产处置损益", "6117": "其他收益", "6605": "研发费用", "6701": "资产减值损失",
    "6702": "信用减值损失", "6751": "信用减值损失",
}
_ALTERNATE_NAMES = {("5001", "开发成本"), ("4104", "未分配利润"), ("4001", "股本"),
                    ("1001", "现金"), ("6403", "营业税金及附加")}


def needs_review(code, name):
    return not name or (_ROOT_HINTS.get(code) != name and (code, name) not in _ALTERNATE_NAMES)


@dataclass(frozen=True)
class ExcelSubject(Subject):
    source_hash: str = ""
    root_settings: str = ""


def _snapshot(paths):
    paths = tuple(Path(path).resolve(strict=True) for path in paths)
    before = [path.stat() for path in paths]
    blobs = [path.read_bytes() for path in paths]
    fingerprints = []
    for path, stat, blob in zip(paths, before, blobs):
        after = path.stat()
        if (stat.st_ino != after.st_ino or stat.st_mtime_ns != after.st_mtime_ns
                or stat.st_size != after.st_size or stat.st_size != len(blob)):
            raise ValueError("读取期间 Excel 文件发生变化，请等待保存完成后重试。")
        fingerprints.append((str(path), stat.st_size, stat.st_mtime_ns, hashlib.sha256(blob).hexdigest()))
    return blobs, tuple(fingerprints)


def _version(fingerprints):
    return hashlib.sha256("".join(item[3] for item in fingerprints).encode()).hexdigest()


def is_current(subject):
    if not isinstance(subject, ExcelSubject):
        return True
    try:
        paths = (subject.project_path, subject.source_path) if subject.source_path else (subject.project_path,)
        return _version(_snapshot(paths)[1]) == subject.source_hash
    except (ValueError, OSError):
        return False


def verify(subject):
    if not is_current(subject):
        raise ValueError("企业 Excel 来源已变更或无法读取，请重新导入并复核。")


def valid_fingerprint(records, count=2):
    try:
        return len(records) == count and _snapshot(item[0] for item in records)[1] == records
    except (ValueError, OSError):
        return False


def _sheet(blob):
    if blob.startswith(b"PK"):
        from openpyxl import load_workbook
        book = load_workbook(BytesIO(blob), read_only=True, keep_links=False)
        try:
            if len(book.worksheets) != 1:
                raise ValueError("请只保留一张工作表。")
            rows = []
            for number, cells in enumerate(book.worksheets[0].rows, 1):
                if any(cell.data_type in ("f", "e", "b") for cell in cells):
                    raise ValueError(f"第 {number} 行存在公式、错误或布尔值，请导出纯数值金额和文本。")
                # 流式导出的 xlsx 可能省略行末空单元格，按表头补齐。
                values = tuple(cell.value for cell in cells)
                if rows and len(values) < len(rows[0]):
                    values += (None,) * (len(rows[0]) - len(values))
                rows.append(values)
            return rows
        finally:
            book.close()
    import xlrd
    book = xlrd.open_workbook(file_contents=blob)
    if book.nsheets != 1:
        raise ValueError("请只保留一张工作表。")
    sheet = book.sheet_by_index(0)
    rows = []
    for number in range(sheet.nrows):
        cells = sheet.row(number)
        if any(cell.ctype in (xlrd.XL_CELL_ERROR, xlrd.XL_CELL_BOOLEAN) for cell in cells):
            raise ValueError(f"第 {number + 1} 行存在错误或布尔值。")
        rows.append(tuple(xlrd.xldate_as_datetime(cell.value, book.datemode)
                          if cell.ctype == xlrd.XL_CELL_DATE else cell.value for cell in cells))
    return rows


def _text(value):
    return "" if value is None else str(value).strip()


def file_role(path):
    """仅探测首行。模板允许多表和公式，不能先走企业导出文件的严格校验。"""
    path = Path(path)
    if path.suffix.lower() == ".xls":
        import xlrd
        book = xlrd.open_workbook(str(path), on_demand=True)
        try:
            sheet = book.sheet_by_index(0)
            header = sheet.row_values(0) if sheet.nrows else ()
        finally:
            book.release_resources()
    else:
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, keep_links=False)
        try:
            header = next(book.worksheets[0].iter_rows(max_row=1, max_col=17, values_only=True), ())
        finally:
            book.close()
    cells = tuple(map(_text, header))
    if cells[:4] == BALANCE_HEADER[:4]:
        return "balance"
    if cells[:4] == JOURNAL_HEADER[:4]:
        return "journal"
    return "template"


def _amount(value):
    if isinstance(value, str) and value.strip() and not re.fullmatch(
            r"[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?", value.strip()):
        raise ValueError("金额不是有效数字，请导出纯数值。")
    number = money(value) or Decimal(0)
    cents = number.quantize(Decimal("0.01"))
    if abs(number - cents) > Decimal("0.000001"):
        raise ValueError("本格式只支持精确到分的本币金额。")
    return cents


def _code(value):
    code = _text(value)
    if not re.fullmatch(r"[0-9]{4}(?:\.[0-9]{2})*", code):
        raise ValueError("科目代码需为四位一级编码、下级以点和两位数字分隔。")
    return code


def _parents(code):
    return [code[:end] for end in range(4, len(code) + 1, 3)]


def _net(values):
    return values[2] - values[3], values[4], values[5], values[8] - values[9]


def _sum(records):
    return tuple(sum(column) for column in zip(*records))


def _balances(sheet):
    if len(sheet) < 4 or tuple(map(_text, sheet[0])) != BALANCE_HEADER or (
            tuple(map(_text, sheet[1])) != ("",) * 4 + ("借方", "贷方") * 5):
        raise ValueError("请选择原格式的科目余额表：前两行为科目代码、科目名称、核算项目及五组借贷列。")
    accounts, auxiliary, totals = {}, defaultdict(list), None
    current = ""
    for number, row in enumerate(sheet[2:], 3):
        if not any(map(_text, row)):
            continue
        code, name, first, second = map(_text, row[:4])
        if totals is not None:
            raise ValueError(f"余额表合计后第 {number} 行仍有数据。")
        try:
            if not any(map(_text, row[4:14])):
                raise ValueError("全部金额为空，不能按零导入。")
            values = tuple(map(_amount, row[4:14]))
            opening, debit, credit, ending = _net(values)
            if values[:2] != values[2:4] or values[4:6] != values[6:8]:
                raise ValueError("年初与期初或本期与累计不一致，请导出全年数据。")
            if opening + debit - credit != ending:
                raise ValueError("期初加借方减贷方与期末不符。")
            if not code and name in ("合计", "总计") and not first and not second:
                totals = values
            elif code and name and not first and not second:
                current = _code(code)
                if current in accounts:
                    raise ValueError("科目编码重复。")
                if (values[2] and values[3]) or (values[8] and values[9]):
                    raise ValueError("科目存在双边余额，不能自动净额填列。")
                accounts[current] = (name, values)
            elif current and not code and not name and first:
                auxiliary[current].append((number, " / ".join(filter(None, (first, second))), values))
            else:
                raise ValueError("无法判断科目或辅助项目归属。")
        except ValueError as exc:
            raise ValueError(f"余额表第 {number} 行：{exc}") from exc
    if not accounts or totals is None or _sum(values for _, values in accounts.values()) != totals:
        raise ValueError("余额表缺少合计或合计与科目行不符，请导出带合计的全年末级余额表。")
    if any(totals[index] != totals[index + 1] for index in range(0, 10, 2)):
        raise ValueError("余额表借贷合计不平。")
    for code, (_, values) in accounts.items():
        if any(parent in accounts for parent in _parents(code)[:-1]):
            raise ValueError(f"{code} 与上级同时列示，请只导出末级科目，避免重复统计。")
        if code in auxiliary and _net(_sum(item[2] for item in auxiliary[code])) != _net(values):
            raise ValueError(f"{code} 辅助核算明细与科目余额或发生额不符。")
    return accounts, dict(auxiliary)


def _journals(sheet):
    if not sheet or tuple(map(_text, sheet[0][:17])) != JOURNAL_HEADER:
        raise ValueError("请选择原格式的凭证序时簿，首行应包含公司、记账日期、期间、凭证号及借贷列。")
    companies, years, periods, names = set(), set(), set(), {}
    entries, vouchers, dates = [], defaultdict(Decimal), {}
    for number, row in enumerate(sheet[1:], 2):
        if not any(map(_text, row)):
            continue
        try:
            company, _, period, kind, voucher, status = map(_text, row[:6])
            if not company or not kind or not voucher or status != "已过账":
                raise ValueError("需有公司、凭证类型和凭证号，且状态为已过账。")
            if _text(row[13]) not in ("人民币", "CNY", "RMB"):
                raise ValueError("当前仅支持人民币。")
            day = row[1].date() if isinstance(row[1], datetime) else date.fromisoformat(_text(row[1]))
            if not isinstance(row[2], str) or period not in (f"{day.year}.{day.month}", f"{day.year}.{day.month:02d}"):
                raise ValueError("期间须为年.月文本，且与记账日期一致。")
            companies.add(company)
            years.add(day.year)
            periods.add(day.month)
            code = _code(row[11])
            parts = _text(row[12]).split("_")
            parents = _parents(code)
            if len(parts) != len(parents):
                raise ValueError("科目名称与编码层级不一致。")
            for parent, part in zip(parents, parts):
                part = part.strip()
                if not part or names.setdefault(parent, part) != part:
                    raise ValueError(f"{parent} 的科目名称缺失或冲突。")
            debit, credit = map(_amount, row[15:17])
            if bool(debit) == bool(credit):
                raise ValueError("分录应有且仅有一方金额。")
            key = day.month, kind, voucher
            if dates.setdefault(key, day) != day:
                raise ValueError("同月同类同号凭证的记账日期不一致。")
            vouchers[key] += debit - credit
            entries.append(JournalRow(day.month, day.isoformat(), f"{kind}-{voucher}", str(number),
                                      _text(row[10]), code, debit, credit))
        except ValueError as exc:
            raise ValueError(f"序时簿第 {number} 行：{exc}") from exc
    if len(companies) != 1 or len(years) != 1 or periods != set(range(1, 13)):
        raise ValueError("首次导入仅支持单一公司、同一年度且覆盖 1–12 月的序时簿。")
    if any(vouchers.values()):
        raise ValueError("序时簿存在借贷不平的凭证，请核对期间、凭证类型及凭证号。")
    return companies.pop(), years.pop(), names, tuple(entries)


@dataclass
class Preview:
    company: str
    year: int
    accounts: dict
    auxiliary: dict
    names: dict
    entries: tuple
    unmatched: tuple
    fingerprints: tuple

    def root_hint(self, code):
        """编码参考不能补成来源原名。"""
        return "" if code in self.names else _ROOT_HINTS.get(code, "")

    def export_review(self, path):
        from .excel_review import export_review
        return export_review(self, path)

    def suggestions(self):
        result = {}
        for root in sorted({code[:4] for code in self.accounts}):
            name = self.names.get(root, self.root_hint(root) if len(self.fingerprints) == 1 else "")
            credit = root.startswith(("2", "4", "60", "61", "63")) or name.endswith("减值准备") or name in (
                "累计折旧", "累计摊销", "坏账准备", "存货跌价准备")
            result[root] = (name, "贷" if credit else "借", root.startswith("6"))
        return result

    def confirm(self, choices, *, accept_unmatched=False):
        if not self.company.strip() or not 1900 <= self.year <= 2200:
            raise ValueError("请确认余额表的公司全称和年度。")
        if self.unmatched and not accept_unmatched:
            raise ValueError("请先复核未匹配凭证，确认只保留在差异清单。")
        if choices.keys() != self.suggestions().keys():
            raise ValueError("一级科目范围有变化。")
        for code, (name, direction, profit) in choices.items():
            if not name.strip() or "/" in name or direction not in ("借", "贷") or not isinstance(profit, bool):
                raise ValueError(f"请确认 {code} 的一级科目名称、方向和类别。")
            if code in self.names and name != self.names[code]:
                raise ValueError(f"{code} 已有原始名称，不允许替换。")
        settings = json.dumps(choices, ensure_ascii=False, sort_keys=True)
        version = _version(self.fingerprints)
        journal = self.fingerprints[1][0] if len(self.fingerprints) == 2 else ""
        scope = "" if journal else json.dumps([self.company, self.year], ensure_ascii=False)
        identity = hashlib.sha256((version + settings + scope).encode()).hexdigest()
        subject = ExcelSubject("excel-" + identity, self.company, self.year, 12,
                               self.fingerprints[0][0], journal,
                               "Excel-" + identity[:10], version, settings)
        verify(subject)
        return subject, self.ledger(subject)

    def _occurrences(self, choices, monthly=None):
        """只剔除明确、完整的本年利润结转凭证，再按末级逐户核对。"""
        if not self.entries or self.names.get("4103") != "本年利润":
            return {}
        vouchers = defaultdict(list)
        for item in self.entries:
            vouchers[item.month, item.voucher].append(item)
        transfers = defaultdict(Decimal)
        blocked = set()
        for lines in vouchers.values():
            if not any(item.code == "4103" for item in lines):
                if monthly is not None:
                    for item in lines:
                        choice = choices.get(item.code[:4])
                        if choice and choice[2] and item.code in self.accounts:
                            amount = (item.debit - item.credit) * (1 if choice[1] == "借" else -1)
                            for parent in _parents(item.code):
                                monthly[parent][item.month - 1] += amount
                continue
            others = [item for item in lines if item.code != "4103"]
            if not all(item.summary == "结转损益" for item in lines) or not all(
                    choices.get(item.code[:4], ("", "", item.code.startswith("6")))[2] for item in others):
                blocked.update(item.code[:4] for item in others)
                continue
            for item in others:
                transfers[item.code] += item.credit - item.debit
        amounts = defaultdict(Decimal)
        for code, (_, values) in self.accounts.items():
            root = code[:4]
            if not choices[root][2]:
                continue
            opening, debit, credit, ending = _net(values)
            if opening or ending or ((debit or credit) and code not in transfers):
                blocked.add(root)
                continue
            amount = debit - credit + transfers[code]
            for parent in _parents(code):
                amounts[parent] += amount if choices[root][1] == "借" else -amount
        closed = {code[:4] for code in transfers}
        return {k: v for k, v in amounts.items() if k[:4] in closed - blocked}

    def ledger(self, subject):
        choices = json.loads(subject.root_settings)
        monthly = defaultdict(lambda: [Decimal(0)] * 12)
        occurrences = self._occurrences(choices, monthly)
        totals = defaultdict(list)
        for code, (_, values) in self.accounts.items():
            for parent in _parents(code):
                totals[parent].append(_net(values))
        rows = []
        for code in sorted(totals):
            root_name, direction, profit = choices[code[:4]]
            path = [root_name] + [self.names.get(parent, parent) for parent in _parents(code)[1:]]
            opening, debit, credit, ending = _sum(totals[code])
            sign = 1 if direction == "借" else -1
            rows.append(LedgerRow(code, path[-1], "/".join(path), direction, sign * opening,
                                  sign * ending, debit, credit, len(path), subject.id, subject.year,
                                  12, is_profit_loss=profit, ledger_id=subject.ledger_id,
                                  period_amount=occurrences.get(code),
                                  monthly_amounts=tuple(monthly[code]) if code in occurrences
                                  and sum(monthly[code]) == occurrences[code] else (None,) * 12))
        return rows


def balance_preview(path, company="", year=0):
    blobs, fingerprints = _snapshot((path,))
    accounts, auxiliary = _balances(_sheet(blobs[0]))
    names = {code: name for code, (name, _) in accounts.items()}
    return Preview(company, year, accounts, auxiliary, names, (), (), fingerprints)


def preview(balance, journal, *, detect_order=False):
    blobs, fingerprints = _snapshot((balance, journal))
    first = _sheet(blobs[0])
    if detect_order and first and tuple(map(_text, first[0][:17])) == JOURNAL_HEADER:
        fingerprints = fingerprints[::-1]
        accounts, auxiliary = _balances(_sheet(blobs[1]))
        company, year, names, entries = _journals(first)
    else:
        accounts, auxiliary = _balances(first)
        company, year, names, entries = _journals(_sheet(blobs[1]))
    movement = defaultdict(lambda: [Decimal(0), Decimal(0)])
    for item in entries:
        movement[item.code][0] += item.debit
        movement[item.code][1] += item.credit
    for code, (name, values) in accounts.items():
        if names.setdefault(code, name) != name:
            raise ValueError(f"{code} 的科目名称在两表中不一致。")
        if tuple(movement[code]) != values[4:6]:
            raise ValueError(f"{code} 的借贷发生额与序时簿不符，请核对主体和期间。")
    unmatched = tuple(item for item in entries if item.code not in accounts)
    if any(any(movement[item.code]) for item in unmatched):
        raise ValueError("序时簿存在余额表未列示且发生额不为零的科目，请补齐科目。")
    return Preview(company, year, accounts, auxiliary, names, entries, unmatched, fingerprints)


def reload_source(subject):
    source = (preview(subject.project_path, subject.source_path) if subject.source_path
              else balance_preview(subject.project_path, subject.name, subject.year))
    if _version(source.fingerprints) != subject.source_hash:
        raise ValueError("企业 Excel 来源已变化，请重新导入并复核。")
    return source


def journals(source, codes, limit):
    if len(source.fingerprints) == 1:
        raise ValueError("仅导入了科目余额表。查看凭证需补充同一公司的全年凭证序时簿。")
    groups = {code: [] for code in codes}
    for item in source.entries:
        if item.code in source.accounts:
            for parent in _parents(item.code):
                if parent in groups:
                    groups[parent].append(item)
    result = {}
    excluded = {parent for item in source.unmatched for parent in _parents(item.code)}
    for code, matches in groups.items():
        matches.sort(key=lambda item: (item.date, int(item.line)), reverse=True)
        result[code] = JournalRows(matches[:limit], complete=code not in excluded and len(matches) <= limit)
    return result


def paper_data(subject, codes, with_journal, limit):
    source = reload_source(subject)
    return _paper_from_snapshot(source, subject, source.ledger(subject), codes, with_journal, limit)


def _paper_from_snapshot(source, subject, ledger, codes, with_journal, limit):
    """整套出册共用一次解析的账表，调用方在每册取数前核对来源版本。"""
    wanted = tuple(dict.fromkeys(codes))
    roots = {row.code for row in ledger if row.level == 1}
    if set(wanted) - roots:
        from . import audit_index
        for index in ("1-070", "1-130", "1-060", "1-380", "1-090"):
            paper = audit_index.find(audit_index.bundled(), index)
            if paper:
                roots.update(r.code for r in audit_index.reserve_components(ledger, paper))
    if not wanted or not set(wanted) <= roots or any(set(_parents(c)[:-1]) & set(wanted) for c in wanted):
        raise ValueError("企业 Excel 底稿需选择已确认的一级科目或已勾稽的备抵分项。")
    rows = tuple(row for row in ledger if set(_parents(row.code)).intersection(wanted))
    auxiliary, checks = [], []
    for row in rows:
        if row.code not in source.auxiliary:
            continue
        sign = 1 if row.direction == "借" else -1
        for number, label, values in source.auxiliary[row.code]:
            opening, debit, credit, ending = _net(values)
            auxiliary.append(AuxiliaryBalanceRow(row.code, row.name, "excel", "核算项目", str(number),
                                                label, row.direction, sign * opening, sign * ending, debit,
                                                credit, subject.id, subject.ledger_id, subject.year, 12))
        checks.append(dict(account_code=row.code, type_code="excel", status="matched",
                           opening_difference=Decimal(0), ending_difference=Decimal(0),
                           note="辅助核算组合维度净额、借贷发生额与科目核对一致"))
    journal = None
    if with_journal:
        groups = journals(source, wanted, limit)
        entries = sorted((item for group in groups.values() for item in group),
                         key=lambda item: (item.date, int(item.line)), reverse=True)
        journal = JournalRows(entries[:limit], complete=len(entries) <= limit and
                              all(group.complete for group in groups.values()))
    warnings = ["企业 Excel：父级由末级汇总，辅助核算按组合维度列示。未提供上年发生额。"]
    if any(row.is_profit_loss and row.period_amount is not None for row in rows):
        warnings.append("本期损益取序时簿借贷净额，剔除与本年利润对应、整张摘要为结转损益的凭证，需复核结转口径。")
    if not subject.source_path:
        warnings.append("仅导入余额表，主体与年度由用户确认，未与序时簿核对。")
    if source.unmatched:
        codes = "、".join(sorted({item.code for item in source.unmatched}))
        warnings.append(f"序时簿有 {len(source.unmatched)} 行未匹配（{codes}），只列入差异清单，不纳入底稿与抽样。")
    return PaperData(rows, wanted, tuple(auxiliary), journal, tuple(checks), tuple(warnings),
                     subject.project_path, SOURCE_TABLES[:len(source.fingerprints)], source.fingerprints)
