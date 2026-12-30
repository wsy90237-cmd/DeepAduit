"""单张订单表的收款统计（只读本地，Decimal 精确计算，不判断利润）。

用户口语一句话（如「帮我看看今天卖了多少」）或点按钮触发：先做只读预览，把日期、订单号、
类型、金额、状态五类列映射展示给用户；只有唯一候选才自动匹配，有两个候选就给样例让人点选。
计算口径是「收款统计」：已付商品计入实收，退款按类型扣一次，配送费单列并计入实收，未付为应收未收。
问题行（缺金额、公式、负退款方向不明、混合币种、重复订单号）标待核，不进入合计。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import re
from pathlib import Path

from . import sheets

def local_today():
    return date.today()


# 五类列的候选词（按优先级），同一类命中多个不同列名即为歧义，交给用户点选。
ROLES = {
    "date": ("日期", "下单日期", "订单日期", "交易日期", "业务日期", "成交日期", "下单时间", "时间"),
    "order": ("订单号", "订单编号", "单号", "编号", "订单", "流水号"),
    "kind": ("类型", "订单类型", "业务类型", "收支类型", "交易类型", "类别", "种类"),
    "amount": ("金额", "价款", "总额", "合计"),
    "status": ("状态", "订单状态", "支付状态", "收款状态", "交易状态"),
}

TYPE_PAID = ("商品", "订单", "销售", "货款", "商品订单")
TYPE_REFUND = ("退款", "退货", "退单", "退回")
TYPE_DELIVERY = ("配送费", "运费", "配送", "跑腿费", "送餐费")
STATUS_PAID = ("已付", "已支付", "已付款", "已收款", "完成", "已完成", "支付成功", "交易成功")
STATUS_UNPAID = ("未付", "未支付", "未付款", "待付", "待支付", "欠款", "未收款")
STATUS_REFUNDED = ("已退", "已退款", "已退单", "退款")

_NUM = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")


def normalize(text):
    return re.sub(r"\s+", "", str(text or "")).strip()


def _money(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip()
    if "," in text:
        if not re.fullmatch(r"-?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", text):
            return None
        text = text.replace(",", "")
    if not _NUM.fullmatch(text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _header_rows(ws, header_row, limit):
    """读取表头与最多 limit 行数据：[(行号, {列名: 原始值}, [公式列])]。"""
    header = None
    rows = []
    for number, cells in enumerate(ws.iter_rows(), 1):
        if number == header_row:
            header = ["" if c.value is None else str(c.value).strip() for c in cells]
            continue
        if header is None:
            continue
        if all(c.value is None for c in cells):
            continue
        values, formulas = {}, []
        for index, cell in enumerate(cells):
            if index >= len(header) or not header[index]:
                continue
            value = cell.value
            values[header[index]] = value
            if isinstance(value, str) and value.startswith("="):
                formulas.append(header[index])
        rows.append((number, values, formulas))
        if len(rows) >= limit:
            break
    return header or [], rows


def _inspect(path):
    from openpyxl import load_workbook

    book = load_workbook(Path(path), read_only=True, data_only=False, keep_links=False)
    try:
        info = sheets.inspect_workbook(path)
        result = []
        for sheet in info["sheets"]:
            ws = book[sheet["name"]]
            ws.reset_dimensions()
            header_row = sheet["suggested_header_row"]
            columns = sheet["columns"]
            header, rows = _header_rows(ws, header_row, 2000)
            result.append({"name": sheet["name"], "header_row": header_row, "columns": columns,
                           "duplicates": sheet["duplicate_columns"], "preview": sheet["preview"],
                           "header": header, "rows": rows, "hidden": sheet["hidden"]})
        return result
    finally:
        book.close()


def _find_column(columns, role):
    """返回 (唯一列名 | None, 候选列名列表)。同一类命中多个不同列名即歧义，不猜。"""
    names = [c["name"] if isinstance(c, dict) else str(c) for c in columns]
    if role == "amount":
        hits = [n for n in names if any(word in n for word in ROLES[role])]
        if len(hits) > 1:
            return None, hits
    for word in ROLES[role]:
        hits = [n for n in names if n == word]
        if len(hits) == 1:
            return hits[0], []
        if len(hits) > 1:
            return None, hits
    # 子串匹配：所有含该词的列都是候选，只有一个才算唯一，不靠词序偏好某个列。
    for word in ROLES[role]:
        hits = [n for n in names if word in n]
        if hits:
            return (hits[0], []) if len(hits) == 1 else (None, hits)
    return None, []


def detect(path, header_row=None):
    """只读识别：返回 {sheets:[{name, header_row, columns, mapping:{role:...}, candidates:{role:[...]}}]}。"""
    found = []
    for sheet in _inspect(path):
        columns = [c["name"] if isinstance(c, dict) else str(c) for c in sheet["columns"]]
        mapping, candidates = {}, {}
        for role in ROLES:
            hit, options = _find_column(sheet["columns"], role)
            if hit:
                mapping[role] = hit
            elif options:
                candidates[role] = options
        currency = [n for n in columns if n in ("币种", "货币", "货币代码")]
        if len(currency) == 1:
            mapping["currency"] = currency[0]
        elif currency:
            candidates["currency"] = currency
        found.append({"name": sheet["name"], "header_row": sheet["header_row"], "columns": columns,
                      "preview": sheet["preview"], "mapping": mapping, "candidates": candidates,
                      "duplicates": sheet["duplicates"], "hidden": sheet["hidden"]})
    return {"path": str(path), "sheets": found}


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    m = re.match(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", text)
    if not m:
        return None
    try:
        return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None


def business_day(text, today=None):
    """从口语里取业务日：今天/明天/昨天/具体日期。默认今天。"""
    today = today or local_today()
    text = normalize(text)
    for word, offset in (("今天", 0), ("今日", 0), ("明天", 1), ("明日", 1), ("昨天", -1), ("昨日", -1)):
        if word in text:
            from datetime import timedelta
            return today + timedelta(days=offset), word
    m = re.search(r"(?:(\d{4})[-/.年])?(\d{1,2})[-/.月](\d{1,2})[日号]?", text)
    if m:
        try:
            year = int(m[1]) if m[1] else today.year
            return date(year, int(m[2]), int(m[3])), "date"
        except ValueError:
            return None, "invalid"
    return today, "今天"


def classify(kind, status):
    k = normalize(kind)
    s = normalize(status)
    if s in STATUS_REFUNDED:
        return "refund"
    if k in TYPE_REFUND:
        return "unknown"
    if s in STATUS_UNPAID:
        return "unpaid"
    if s in STATUS_PAID:
        if k in TYPE_DELIVERY:
            return "delivery"
        if k in TYPE_PAID:
            return "paid"
    return "unknown"


def _fmt(value):
    value = Decimal(value)
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def compute(path, sheet, mapping, day, *, exclude=(), today=None):
    """按收款口径计算；exclude 为本次排除的类别（如 {"delivery"}）。返回结构化结果，含对应行与待核。"""
    from openpyxl import load_workbook

    today = today or local_today()
    day = day or today
    book = load_workbook(Path(path), read_only=True, data_only=False, keep_links=False)
    try:
        info = sheets.inspect_workbook(path)
        match = next((s for s in info["sheets"] if s["name"] == sheet), None)
        if match is None:
            raise ValueError("找不到该工作表。")
        ws = book[sheet]
        ws.reset_dimensions()
        header_row = match["suggested_header_row"]
        header, rows = _header_rows(ws, header_row, 10 ** 6)
    finally:
        book.close()
    cols = mapping
    pending, candidates, excluded_rows, currencies, skipped = [], [], [], set(), []
    seen_orders = {}
    for number, values, formulas in rows:
        raw_date = values.get(cols["date"])
        when = parse_date(raw_date)
        if when is None:
            if any(v is not None for v in values.values()):
                pending.append({"row": number, "reason": "日期无法识别",
                                "values": {k: "" if v is None else str(v) for k, v in values.items()}})
            continue
        if when != day:
            if normalize(values.get(cols["order"])) or normalize(values.get(cols["amount"])):
                skipped.append({"row": number, "order": "" if values.get(cols["order"]) is None else str(values.get(cols["order"])),
                                "kind": "" if values.get(cols["kind"]) is None else str(values.get(cols["kind"])),
                                "amount": "" if values.get(cols["amount"]) is None else str(values.get(cols["amount"])),
                                "day": when.isoformat()})
            continue
        order = values.get(cols["order"])
        kind_raw = values.get(cols["kind"])
        status_raw = values.get(cols["status"])
        raw_amount = values.get(cols["amount"])
        kind = classify(kind_raw, status_raw)
        row = {"row": number, "order": "" if order is None else str(order),
               "kind": "" if kind_raw is None else str(kind_raw),
               "status": "" if status_raw is None else str(status_raw),
               "amount": None if raw_amount is None else str(raw_amount), "category": kind}
        row["order"] = row["order"].strip()
        if not row["order"] or cols["order"] in formulas:
            row["pending"] = "订单号缺失或为公式"
            pending.append(row)
            continue
        seen_orders[row["order"]] = seen_orders.get(row["order"], 0) + 1
        if cols["amount"] in formulas:
            row["pending"] = "金额是公式，未计算"
            pending.append(row)
            continue
        amount = _money(raw_amount)
        if amount is None or not amount.is_finite():
            row["pending"] = "金额为空或不是数字"
            pending.append(row)
            continue
        currency = values.get(cols["currency"]) if cols.get("currency") else None
        if cols.get("currency"):
            unit = normalize(currency).upper()
            if unit in ("人民币", "元", "RMB"):
                unit = "CNY"
            currencies.add(unit)
            if unit != "CNY":
                row["pending"] = "币种缺失或非人民币，未折算"
                pending.append(row)
                continue
        if kind == "refund" and amount <= 0:
            row["pending"] = "退款为负数或 0，方向不明（可能已按负数记账）"
            pending.append(row)
            continue
        if amount < 0:
            row["pending"] = "金额为负，请核对方向"
            pending.append(row)
            continue
        if kind == "unknown":
            row["pending"] = "类型或状态无法识别"
            pending.append(row)
            continue
        candidates.append(row)
    # 重复订单号：同一天同一订单出现多次，不进入合计，提示人工核对。
    mixed_currency = len(currencies) > 1
    included, excluded_rows = [], []
    for row in candidates:
        if mixed_currency:
            row["pending"] = "多种币种，暂不合计"
            pending.append(row)
        elif seen_orders[row["order"]] > 1:
            row["pending"] = "订单号重复，未计入合计"
            pending.append(row)
        elif row["category"] in exclude:
            excluded_rows.append(row)
        else:
            included.append(row)
    totals = {"paid": Decimal("0"), "refund": Decimal("0"), "delivery": Decimal("0"), "unpaid": Decimal("0")}
    counts = {"paid": 0, "refund": 0, "delivery": 0, "unpaid": 0}
    for row in included:
        totals[row["category"]] += _money(row["amount"])
        counts[row["category"]] += 1
    # 被排除类别的金额另记一份，用于「148 → 140，少算配送费 8 元」这类变化说明。
    excluded_totals = {"paid": Decimal("0"), "refund": Decimal("0"), "delivery": Decimal("0"), "unpaid": Decimal("0")}
    for row in excluded_rows:
        excluded_totals[row["category"]] += _money(row["amount"])
    net = None if mixed_currency else totals["paid"] + totals["delivery"] - totals["refund"]
    complete = not pending and not mixed_currency
    if mixed_currency:
        sentence = "检测到多种币种，金额未合计，请先统一币种后再统计。"
    elif pending:
        sentence = f"今天已核对部分净收 {_fmt(net)} 元，另有 {len(pending)} 行待核，未计入合计。"
    else:
        parts = [f"今天净收 {_fmt(net)} 元"]
        if "refund" not in exclude:
            parts.append(f"已扣退款 {_fmt(totals['refund'])} 元")
        if "delivery" not in exclude:
            parts.append(f"含配送费 {_fmt(totals['delivery'])} 元")
        sentence = "，".join(parts) + "。"
        if totals["unpaid"]:
            sentence += f"还有 {_fmt(totals['unpaid'])} 元未付。"
    if exclude and not mixed_currency:
        labels = {"delivery": "配送费", "refund": "退款", "unpaid": "未付"}
        sentence += "已排除" + "、".join(labels.get(k, k) for k in sorted(exclude)) + "。"
    if day != today:
        sentence = sentence.replace("今天", day.isoformat() + " ")
    return {
        "type": "order_receipt", "sheet": sheet, "day": day.isoformat(),
        "net": net, "paid": totals["paid"], "refund": totals["refund"],
        "delivery": totals["delivery"], "unpaid": totals["unpaid"],
        "counts": counts, "included": included, "excluded": excluded_rows, "pending": pending,
        "skipped": skipped, "excluded_totals": excluded_totals,
        "complete": complete, "mixed_currency": mixed_currency, "exclude": sorted(exclude),
        "summary": sentence, "verified": complete, "note": "这是收款统计，不是利润。",
    }


def describe(result):
    """结果卡摘要：保留本地已算好的句子，不把待核说成完整结论。"""
    return result["summary"]
