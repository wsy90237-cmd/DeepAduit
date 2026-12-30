"""可复核表格任务：一致副本取数、检查点续作、原子写入与独立回读核验。

覆盖两类任务：
- ``transfer_review``：资金往来异常线索筛查，保留模板、公式、调整分录与未选期间；
- ``dedupe_conflicts``：通用表格去重并标出冲突，容忍列名变化和可选字段缺失。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import agent_checkpoints

TASK_VERSION = 1
MAX_SOURCE_BYTES = 16 * 1024 * 1024
REVIEW_SHEET = "异常资金往来复核"
SUMMARY_SHEET = "复核汇总"
RETAINED_SHEET = "保留名单"
CONFLICT_SHEET = "冲突明细"

RULE_NAMES = {
    "large": "大额交易",
    "round": "大额整数",
    "reciprocal": "当日双向往来",
    "personal": "个人或非经营性往来",
    "duplicate": "重复流水",
}
RULE_RISKS = {
    "large": "核对合同、审批与银行回单，确认大额交易的真实性与商业实质。",
    "round": "关注是否为凑整、拆分或资金回流安排，核对原始单据。",
    "reciprocal": "关注当日对冲或回流是否具有真实交易背景，核对双方协议。",
    "personal": "关注个人或关联方非经营性占款、借款审批及归还情况。",
    "duplicate": "核对是否重复记账或重复付款，确认凭证唯一性。",
}

_TRANSFER_ALIASES = {
    "date": ("交易日期", "记账日期", "发生日期", "日期", "date", "time", "transactiondate"),
    "payer": ("付款方", "付款人", "付款账户", "转出方", "付方", "付款单位", "from", "payer"),
    "payee": ("收款方", "收款人", "收款账户", "转入方", "收方", "收款单位", "to", "payee"),
    "amount": ("金额", "交易金额", "发生额", "转账金额", "amount", "money"),
    "summary": ("摘要", "用途", "备注", "附言", "说明", "description", "remark", "memo"),
    "voucher": ("凭证号", "凭证编号", "单据号", "流水号", "交易流水号", "编号", "voucher", "serial"),
    "nature": ("往来性质", "对方类型", "交易类型", "类型", "性质", "category", "type"),
}
_DEDUPE_ALIASES = {
    "name": ("姓名", "名字", "报名人", "参与者", "参加人", "成员姓名", "name", "participant", "studentname"),
    "phone": ("联系电话", "手机号码", "手机号", "电话", "手机", "联系方式", "phone", "mobile", "tel"),
    "activity": ("活动项目", "报名项目", "活动", "项目", "场次", "课程", "activity", "course", "event"),
    "team": ("所在单位", "单位", "班级", "部门", "组别", "团队", "team", "group", "class", "organization"),
    "email": ("电子邮箱", "邮箱", "email", "mail"),
    "code": ("编号", "学号", "工号", "证件号", "身份证号", "id", "code"),
    "note": ("备注", "说明", "note", "remark"),
}
_DEDUPE_LABELS = {"name": "姓名", "phone": "联系电话", "activity": "活动项目",
                  "team": "单位/班级", "email": "电子邮箱", "code": "编号", "note": "备注"}
_PERSONAL_WORDS = ("个人", "自然人", "关联方", "借款", "备用金", "往来款", "无合同", "咨询费",
                   "服务费", "还款", "垫款", "拆借")


class ReviewError(Exception):
    """任务无法继续的用户可读原因。"""


class StaleSourceError(ReviewError):
    """来源在原表被读取后发生变化，必须重新复核。"""


def default_checkpoint_dir():
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ZSZH-TB" / "review-tasks"


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _sha256_bytes(blob):
    return hashlib.sha256(blob).hexdigest()


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_consistent(path):
    """读取期间文件被改动即停止，返回字节与指纹。"""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        raise ReviewError("目前仅支持 .xlsx 工作簿。")
    if not path.is_file():
        raise ReviewError(f"找不到文件：{path.name}")
    before = path.stat()
    if before.st_size > MAX_SOURCE_BYTES:
        raise ReviewError(f"文件超过 16 MB：{path.name}")
    blob = path.read_bytes()
    after = path.stat()
    if (before.st_ino != after.st_ino or before.st_mtime_ns != after.st_mtime_ns
            or before.st_size != after.st_size or after.st_size != len(blob)):
        raise StaleSourceError("读取期间文件发生变化，请等待保存完成后重新核对。")
    return blob, {"size": len(blob), "mtime_ns": before.st_mtime_ns,
                  "sha256": _sha256_bytes(blob)}


def _validate_paths(source_path, output_path, template_path, authorized_root):
    source = Path(source_path)
    output = Path(output_path)
    template = Path(template_path) if template_path else None
    if authorized_root:
        root = Path(authorized_root).resolve()
    else:
        root = source.resolve().parent
    if source.resolve().parent != root:
        raise ReviewError("来源文件不在授权目录内。")
    if output.resolve().parent != root:
        raise ReviewError("输出文件不在授权目录内。")
    if template is not None and template.resolve().parent != root:
        raise ReviewError("模板文件不在授权目录内。")
    if output.suffix.lower() != ".xlsx":
        raise ReviewError("输出文件必须使用 .xlsx 后缀。")
    if output.resolve() == source.resolve():
        raise ReviewError("输出文件不能覆盖来源文件。")
    if template is not None:
        if template.resolve() == output.resolve():
            raise ReviewError("输出文件不能覆盖模板文件。")
        if template.resolve() == source.resolve():
            raise ReviewError("模板文件不能与来源文件相同。")
    return root, source.resolve(), output.resolve(), template.resolve() if template else None


def _clean_project(project):
    data = dict(project or {})
    return {
        "subject": str(data.get("subject") or "").strip(),
        "subject_id": str(data.get("subject_id") or "").strip(),
        "period": str(data.get("period") or "").strip(),
        "tb_version": str(data.get("tb_version") or data.get("ledger_digest") or "").strip(),
        "ledger_digest": str(data.get("ledger_digest") or "").strip(),
    }


def _normal_header(text):
    return re.sub(r"[\s_\-]+", "", str(text or "")).casefold()


def _map_columns(header, aliases, required, kind_label):
    normalized = [_normal_header(item) for item in header]
    mapping = {}
    for field, names in aliases.items():
        candidates = {_normal_header(name) for name in names}
        hits = [index for index, value in enumerate(normalized) if value and value in candidates]
        if len(hits) > 1:
            titles = "、".join(str(header[index]) for index in hits)
            raise ReviewError(f"表头存在多个可匹配“{_DEDUPE_LABELS.get(field, field)}”的列：{titles}，无法确定取数列。")
        if hits:
            mapping[field] = hits[0]
    missing = [field for field in required if field not in mapping]
    if missing:
        labels = {"date": "交易日期", "payer": "付款方", "payee": "收款方", "amount": "金额",
                  "name": "姓名"}
        names = "、".join(labels.get(field, field) for field in missing)
        present = "、".join(item for item in header if item) or "（空）"
        raise ReviewError(f"{kind_label}缺少必要列：{names}。当前表头：{present}。")
    return mapping


def _parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("日期为空")
    cleaned = (text.replace("年", "-").replace("月", "-").replace("日", "")
               .replace("/", "-").replace(".", "-").strip())
    cleaned = re.sub(r"\s+.*$", "", cleaned)
    for fmt in ("%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"无法识别的日期：{text}")


def _parse_amount(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("金额为空")
    if isinstance(value, (int, float, Decimal)):
        number = Decimal(str(value))
    else:
        text = str(value).strip().replace(",", "").replace("¥", "").replace("￥", "")
        if not re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]{1,2})?", text):
            raise ValueError(f"金额不是有效数字：{value}")
        number = Decimal(text)
    if abs(number) > Decimal("999999999999.99"):
        raise ValueError("金额超出可核对范围")
    return number.quantize(Decimal("0.01"))


def _format_money(value):
    return f"{Decimal(value):,.2f}"


def _in_period(day, period):
    text = str(period or "").strip()
    if not text:
        return True
    match = re.fullmatch(r"(\d{4})(?:-(\d{1,2}))?", text)
    if not match:
        raise ReviewError("期间格式应为 YYYY 或 YYYY-MM。")
    year = int(match.group(1))
    if day.year != year:
        return False
    if match.group(2):
        return day.month == int(match.group(2))
    return True


def _read_table(path):
    book = load_workbook(path, data_only=False, read_only=True, keep_links=False)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator, None)
        if header is None:
            raise ReviewError("来源工作表为空。")
        header = ["" if value is None else str(value).strip() for value in header]
        records = []
        for number, row in enumerate(iterator, 2):
            values = tuple(row)
            if not values or all(value is None or (isinstance(value, str) and not value.strip())
                                 for value in values):
                continue
            records.append((number, values))
        return sheet.title, header, records
    finally:
        book.close()


def _cell(values, mapping, field, default=""):
    index = mapping.get(field)
    if index is None or index >= len(values):
        return default
    value = values[index]
    return "" if value is None else value


def _column_names(header, mapping):
    return {field: (header[index] if index < len(header) else "") for field, index in mapping.items()}


# ---------------------------------------------------------------------------
# 资金往来异常规则
# ---------------------------------------------------------------------------


def _analyze_transfer(snapshot_path, project, options):
    title, header, records = _read_table(snapshot_path)
    mapping = _map_columns(header, _TRANSFER_ALIASES,
                           ("date", "payer", "payee", "amount"), "资金往来表")
    columns = _column_names(header, mapping)
    limitations = []
    if "summary" not in mapping:
        limitations.append("源表缺少摘要/用途列，异常线索仅依据日期、收付方、金额与编号。")
    if "voucher" not in mapping:
        limitations.append("源表缺少凭证号列，无法核对凭证附件与记账期间。")
    if "nature" not in mapping:
        limitations.append("源表缺少往来性质/对方类型列，个人或非经营性往来只能依据摘要关键词识别。")
    limitations.append("仅依据资金往来流水表内字段筛查，未核验合同、发票、银行回单或审批单等原始凭据。")
    limitations.append("异常规则为本地启发式筛查，命中仅为待复核线索，不构成审计结论或舞弊认定。")
    period = project.get("period", "")
    if period:
        limitations.append(f"仅对所选期间 {period} 内交易执行异常规则；期间外交易未纳入异常统计，原表数据保留。")
    else:
        limitations.append("未提供明确期间，按来源表全部日期范围筛查，期间归属需人工复核。")
    for label, key in (("主体", "subject"), ("期间", "period"), ("TB版本", "tb_version")):
        if not project.get(key):
            limitations.append(f"未提供{label}信息，任务上下文不完整，需人工确认适用范围。")

    parsed = []
    for row_number, values in records:
        raw_date = _cell(values, mapping, "date")
        try:
            day = _parse_date(raw_date)
        except ValueError:
            raise ReviewError(f"第 {row_number} 行交易日期无法识别，已停止取数，请先核对源表。") from None
        try:
            amount = _parse_amount(_cell(values, mapping, "amount"))
        except ValueError:
            raise ReviewError(f"第 {row_number} 行金额无法确认，已停止取数，请先核对源表。") from None
        payer = str(_cell(values, mapping, "payer")).strip()
        payee = str(_cell(values, mapping, "payee")).strip()
        if not payer or not payee:
            raise ReviewError(f"第 {row_number} 行付款方或收款方为空，已停止取数，请先核对源表。")
        summary = str(_cell(values, mapping, "summary")).strip()
        voucher = str(_cell(values, mapping, "voucher")).strip()
        nature = str(_cell(values, mapping, "nature")).strip()
        parsed.append({"row": row_number, "date": day, "payer": payer, "payee": payee,
                       "amount": amount, "summary": summary, "voucher": voucher, "nature": nature})

    in_period = [item for item in parsed if _in_period(item["date"], period)]
    out_period = [item for item in parsed if item not in in_period]
    in_total = sum((item["amount"] for item in in_period), Decimal("0.00"))
    out_total = sum((item["amount"] for item in out_period), Decimal("0.00"))
    raw_total = sum((item["amount"] for item in parsed), Decimal("0.00"))

    large = Decimal(str(options.get("large_amount", 100000)))
    round_min = Decimal(str(options.get("round_min", 50000)))
    round_div = Decimal(str(options.get("round_divisor", 10000)))
    hits = {item["row"]: [] for item in in_period}

    def add(item, code, detail):
        hits.setdefault(item["row"], []).append((code, detail))

    for item in in_period:
        amount = item["amount"]
        if abs(amount) >= large:
            add(item, "large", f"金额 {_format_money(amount)} 元达到大额阈值 {_format_money(large)} 元。")
        if abs(amount) >= round_min and abs(amount) % round_div == 0:
            add(item, "round", f"金额 {_format_money(amount)} 元为大额整数（{_format_money(round_div)} 的整数倍）。")
        marker = f"{item['nature']} {item['summary']}"
        if any(word in marker for word in _PERSONAL_WORDS):
            reason = item["nature"] or item["summary"] or "摘要提示非经营性往来"
            add(item, "personal", f"往来性质或摘要显示“{reason}”，需核对商业实质与审批。")

    def norm(text):
        return re.sub(r"\s+", "", str(text or "")).casefold()

    # 同一组日期与无向收付方对中，两个方向都出现即视为当日双向往来。
    pairs = {}
    for item in in_period:
        key = (item["date"], tuple(sorted((norm(item["payer"]), norm(item["payee"])))))
        pairs.setdefault(key, []).append(item)
    for (day, pair), items in pairs.items():
        directions = {(norm(item["payer"]), norm(item["payee"])) for item in items}
        if len(pair) == 2 and pair[0] != pair[1] and len(directions) >= 2:
            for item in items:
                reverse = [other for other in items if norm(other["payer"]) == norm(item["payee"])
                           and norm(other["payee"]) == norm(item["payer"])]
                if reverse:
                    refs = "、".join(str(other["row"]) for other in reverse)
                    add(item, "reciprocal", f"与第 {refs} 行构成当日双向往来。")

    # 重复流水：优先凭证号，缺失时结合摘要；仅在同一期间内判断。
    duplicates = {}
    for item in in_period:
        if item["voucher"]:
            key = (item["date"], norm(item["payer"]), norm(item["payee"]), item["amount"], item["voucher"])
        else:
            key = (item["date"], norm(item["payer"]), norm(item["payee"]), item["amount"], norm(item["summary"]))
        duplicates.setdefault(key, []).append(item)
    for group in duplicates.values():
        if len(group) > 1:
            for item in group:
                refs = "、".join(str(other["row"]) for other in group if other["row"] != item["row"])
                add(item, "duplicate", f"与第 {refs} 行记录重复（日期、收付方、金额及凭证/摘要一致）。")

    findings = []
    rule_hits = {name: 0 for name in RULE_NAMES.values()}
    for item in in_period:
        entries = hits.get(item["row"]) or []
        if not entries:
            continue
        codes = list(dict.fromkeys(code for code, _ in entries))
        for code in codes:
            rule_hits[RULE_NAMES[code]] += 1
        findings.append({
            "row": item["row"], "date": item["date"].isoformat(), "payer": item["payer"],
            "payee": item["payee"], "amount": str(item["amount"]), "summary": item["summary"],
            "voucher": item["voucher"], "nature": item["nature"], "codes": codes,
            "rules": [RULE_NAMES[code] for code in codes],
            "detail": " ".join(detail for _, detail in entries),
            "risk": " ".join(dict.fromkeys(RULE_RISKS[code] for code in codes)),
        })
    findings_total = sum((Decimal(item["amount"]) for item in findings), Decimal("0.00"))
    evidence = {
        "sheet": title, "raw_rows": len(parsed), "in_period_rows": len(in_period),
        "out_of_period_rows": len(out_period), "raw_total": str(raw_total),
        "in_period_total": str(in_total), "out_of_period_total": str(out_total),
        "findings": len(findings), "findings_total": str(findings_total),
        "rule_hits": rule_hits,
    }
    return {"columns": columns, "evidence": evidence, "findings": findings,
            "limitations": limitations, "rule_version": "transfer-rules-v1"}


# ---------------------------------------------------------------------------
# 通用去重与冲突标注
# ---------------------------------------------------------------------------


def _norm_text(value):
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _norm_phone(value):
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    return digits


def _display(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "" if value is None else str(value).strip()


def _analyze_dedupe(snapshot_path, project, options):
    title, header, records = _read_table(snapshot_path)
    mapping = _map_columns(header, _DEDUPE_ALIASES, ("name",), "报名/名单表")
    columns = _column_names(header, mapping)
    limitations = []
    if "phone" not in mapping:
        limitations.append("缺少联系电话列，仅按姓名去重，同名不同人可能被误合并，需人工复核。")
    if "activity" not in mapping:
        limitations.append("缺少活动项目列，仅按现有列去重与标注冲突。")
    if "team" not in mapping:
        limitations.append("缺少单位/班级列，分组冲突检查未覆盖该项。")
    limitations.append("去重仅按联系电话（缺失时按姓名）归并，不自动删除原始记录；冲突项需人工确认保留哪条。")

    rows = []
    problems = []
    for row_number, values in records:
        item = {field: _display(_cell(values, mapping, field)) for field in _DEDUPE_ALIASES}
        if not _norm_text(item["name"]):
            problems.append({"row": row_number, "reason": "缺少姓名，无法归并，需人工确认。",
                             "values": item})
            continue
        rows.append({"row": row_number, **item})

    if problems:
        refs = "、".join(str(item["row"]) for item in problems[:10])
        limitations.append(f"第 {refs} 行缺少姓名，未参与去重，已在冲突明细列为待人工确认。")

    phone_groups = {}
    name_to_phones = {}
    for item in rows:
        phone = _norm_phone(item.get("phone"))
        name = _norm_text(item.get("name"))
        if phone:
            phone_groups.setdefault(phone, []).append(item)
            name_to_phones.setdefault(name, [])
            if phone not in name_to_phones[name]:
                name_to_phones[name].append(phone)

    groups = {}
    order = []
    for item in rows:
        phone = _norm_phone(item.get("phone"))
        name = _norm_text(item.get("name"))
        missing_phone = False
        if phone:
            key = ("phone", phone)
        elif name in name_to_phones and name_to_phones[name]:
            key = ("phone", name_to_phones[name][0])
            missing_phone = True
        else:
            key = ("name", name)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append({**item, "_missing_phone": missing_phone})

    fields = ["name", "phone", "activity", "team", "email", "code", "note"]
    retained, conflicts = [], []
    for group_number, key in enumerate(order, 1):
        items = sorted(groups[key], key=lambda item: item["row"])
        conflicts_in_group = []
        for field in fields:
            if field not in mapping:
                continue
            values = []
            missing = False
            for item in items:
                value = item.get(field, "")
                if field == "phone":
                    normalized = _norm_phone(value)
                else:
                    normalized = _norm_text(value)
                if not normalized:
                    missing = True
                values.append((item["row"], value, normalized))
            distinct = {normalized for _, _, normalized in values if normalized}
            if len(distinct) > 1 or (missing and distinct):
                if field == "phone" and missing and len(distinct) <= 1:
                    note = "同组记录联系电话缺失或不一致，需人工确认。"
                else:
                    note = "同组记录该字段值不一致，需人工确认保留哪条。"
                conflicts_in_group.append((field, values, note))
        exact = all(item["row"] for item in items) and not conflicts_in_group and len(items) > 1
        most_filled = max(items, key=lambda item: (sum(bool(_norm_text(item.get(field))) for field in fields), -item["row"]))
        if conflicts_in_group:
            status = "存在冲突待人工确认"
        elif len(items) > 1:
            status = "已合并完全重复"
        else:
            status = "唯一记录"
        retained.append({
            "group": group_number, "rows": [item["row"] for item in items],
            "source_rows": "/".join(str(item["row"]) for item in items),
            "name": most_filled.get("name", ""), "phone": most_filled.get("phone", ""),
            "activity": most_filled.get("activity", ""), "team": most_filled.get("team", ""),
            "email": most_filled.get("email", ""), "code": most_filled.get("code", ""),
            "note": most_filled.get("note", ""), "duplicates": len(items), "status": status,
            "exact_duplicate": exact,
        })
        for field, values, note in conflicts_in_group:
            conflicts.append({
                "group": group_number, "rows": "/".join(str(row) for row, _, _ in values),
                "field": _DEDUPE_LABELS[field],
                "values": " | ".join(f"第{row}行：{value or '（空）'}" for row, value, _ in values),
                "note": note,
            })

    conflict_groups = len({item["group"] for item in conflicts})
    evidence = {
        "sheet": title, "raw_rows": len(records), "unique_records": len(retained),
        "merged_duplicates": sum(item["duplicates"] - 1 for item in retained),
        "conflict_groups": conflict_groups, "conflict_items": len(conflicts),
        "problem_rows": len(problems), "detail_rows": len(conflicts) + len(problems),
        "exact_duplicates": sum(max(0, item["duplicates"] - 1) for item in retained if item["exact_duplicate"]),
    }
    return {"columns": columns, "evidence": evidence, "retained": retained,
            "conflicts": conflicts, "problems": problems, "limitations": limitations,
            "rule_version": "dedupe-rules-v1"}


# ---------------------------------------------------------------------------
# 输出工作簿
# ---------------------------------------------------------------------------


def _style_header(sheet, width_map=None):
    fill = PatternFill("solid", fgColor="E8EEF7")
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = fill
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    sheet.freeze_panes = "A2"
    if width_map:
        for index, width in enumerate(width_map, 1):
            sheet.column_dimensions[get_column_letter(index)].width = width


def _write_summary(sheet, rows, limitations):
    sheet.append(["项目", "内容"])
    _style_header(sheet, [32, 86])
    for label, value in rows:
        sheet.append([label, value])
        cell = sheet.cell(row=sheet.max_row, column=2)
        if isinstance(value, str) and value.startswith("="):
            cell.value = value
        cell.alignment = Alignment(vertical="top", wrap_text=True)
    sheet.append([])
    sheet.append(["缺凭据与范围限制", "说明"])
    for cell in sheet[sheet.max_row]:
        cell.font = Font(bold=True)
    for line in limitations:
        sheet.append(["限制", line])
        sheet.cell(row=sheet.max_row, column=2).alignment = Alignment(vertical="top", wrap_text=True)


def _template_snapshot(task):
    template = task.get("template")
    return Path(template["snapshot"]) if template else None


def _open_template(task):
    snapshot = _template_snapshot(task)
    if snapshot is None:
        book = Workbook()
        book.remove(book.active)
        return book
    return load_workbook(snapshot, data_only=False, keep_links=False)


def _check_sheet_names(book, names):
    for name in names:
        if name in book.sheetnames:
            raise ReviewError(f"模板已包含同名工作表“{name}”，未覆盖模板，请调整模板后重试。")


def _build_transfer_book(task):
    book = _open_template(task)
    _check_sheet_names(book, (REVIEW_SHEET, SUMMARY_SHEET))
    detail = book.create_sheet(REVIEW_SHEET)
    detail.append(["序号", "来源行", "交易日期", "付款方", "收款方", "金额", "摘要",
                   "命中规则", "规则说明", "关注点", "复核状态", "资料依据"])
    _style_header(detail, [8, 10, 14, 22, 22, 16, 26, 22, 52, 46, 16, 18])
    findings = task.get("findings") or []
    for index, item in enumerate(findings, 1):
        detail.append([index, item["row"], item["date"], item["payer"], item["payee"],
                       float(Decimal(item["amount"])), item["summary"],
                       "、".join(item["rules"]), item["detail"], item["risk"],
                       "待人工复核", "源表第 %d 行" % item["row"]])
        amount_cell = detail.cell(row=detail.max_row, column=6)
        amount_cell.number_format = "#,##0.00"
        for column in (7, 9, 10):
            detail.cell(row=detail.max_row, column=column).alignment = Alignment(vertical="top", wrap_text=True)
    last = len(findings) + 1
    total_row = last + 1
    detail.cell(row=total_row, column=1, value="合计")
    if findings:
        detail.cell(row=total_row, column=6, value=f"=SUM(F2:F{last})")
    else:
        detail.cell(row=total_row, column=6, value=0)
    detail.cell(row=total_row, column=6).number_format = "#,##0.00"
    detail.cell(row=total_row, column=1).font = Font(bold=True)

    summary = book.create_sheet(SUMMARY_SHEET)
    evidence = task["evidence"]
    project = task["project"]
    count_formula = (f"=COUNTA('{REVIEW_SHEET}'!B2:B{last})" if findings else 0)
    amount_formula = (f"=SUM('{REVIEW_SHEET}'!F2:F{last})" if findings else 0)
    rows = [
        ("任务编号", task["task_id"]),
        ("任务类型", "异常资金往来复核（本地规则筛查）"),
        ("主体", project.get("subject") or "未提供"),
        ("期间", project.get("period") or "未指定"),
        ("TB版本", project.get("tb_version") or "未提供"),
        ("授权目录", task["authorization"]["root"]),
        ("来源文件", task["source"]["name"]),
        ("来源SHA-256", task["source"]["sha256"]),
        ("模板文件", (task.get("template") or {}).get("name", "未提供（新建工作簿）")),
        ("模板SHA-256", (task.get("template") or {}).get("sha256", "")),
        ("原始流水笔数", evidence["raw_rows"]),
        ("期间内笔数", evidence["in_period_rows"]),
        ("期间外笔数（未纳入异常统计）", evidence["out_of_period_rows"]),
        ("原始金额合计", float(Decimal(evidence["raw_total"]))),
        ("期间内金额合计", float(Decimal(evidence["in_period_total"]))),
        ("命中异常笔数", count_formula),
        ("命中异常金额合计", amount_formula),
        ("规则版本", task.get("rule_version", "transfer-rules-v1")),
        ("生成时间", task.get("finished_at") or _now()),
        ("数据来源说明", "仅从一致副本读取；原文件、模板、公式、调整分录与未选期间未修改"),
        ("复核状态", "线索待人工复核，不构成审计结论"),
    ]
    _write_summary(summary, rows, task.get("limitations") or [])
    return book


def _build_dedupe_book(task):
    book = Workbook()
    book.remove(book.active)
    retained_sheet = book.create_sheet(RETAINED_SHEET)
    retained_sheet.append(["序号", "来源行", "姓名", "联系电话", "活动项目", "单位/班级",
                           "电子邮箱", "编号", "备注", "重复条数", "状态"])
    _style_header(retained_sheet, [8, 14, 16, 18, 22, 20, 24, 14, 24, 12, 24])
    retained = task.get("retained") or []
    for index, item in enumerate(retained, 1):
        retained_sheet.append([index, item["source_rows"], item["name"], item["phone"],
                               item["activity"], item["team"], item["email"], item["code"],
                               item["note"], item["duplicates"], item["status"]])
    conflict_sheet = book.create_sheet(CONFLICT_SHEET)
    conflict_sheet.append(["序号", "组序号", "来源行", "字段", "不同取值", "说明", "复核状态"])
    _style_header(conflict_sheet, [8, 10, 16, 18, 56, 52, 18])
    detail_rows = []
    for item in task.get("conflicts") or []:
        detail_rows.append([item["group"], item["rows"], item["field"], item["values"], item["note"]])
    for item in task.get("problems") or []:
        detail_rows.append(["问题行", str(item["row"]), "必填项-姓名", "（空）", item["reason"]])
    for index, row in enumerate(detail_rows, 1):
        conflict_sheet.append([index, *row, "待人工确认"])
        for column in (5, 6):
            conflict_sheet.cell(row=conflict_sheet.max_row, column=column).alignment = Alignment(vertical="top", wrap_text=True)

    summary = book.create_sheet(SUMMARY_SHEET)
    evidence = task["evidence"]
    project = task["project"]
    retained_last = len(retained) + 1
    detail_last = len(detail_rows) + 1
    retained_formula = (f"=COUNTA('{RETAINED_SHEET}'!C2:C{retained_last})" if retained else 0)
    detail_formula = (f"=COUNTA('{CONFLICT_SHEET}'!D2:D{detail_last})" if detail_rows else 0)
    columns = task.get("columns") or {}
    mapping_text = "；".join(f"{name}→{_DEDUPE_LABELS.get(field, field)}"
                             for field, name in columns.items()) or "未识别"
    rows = [
        ("任务编号", task["task_id"]),
        ("任务类型", "活动报名/名单去重并标出冲突"),
        ("主体", project.get("subject") or "未提供"),
        ("期间", project.get("period") or "未指定"),
        ("TB版本", project.get("tb_version") or "未提供"),
        ("授权目录", task["authorization"]["root"]),
        ("来源文件", task["source"]["name"]),
        ("来源SHA-256", task["source"]["sha256"]),
        ("列映射", mapping_text),
        ("原始记录数", evidence["raw_rows"]),
        ("去重后记录数", retained_formula),
        ("完全重复合并条数", evidence["exact_duplicates"]),
        ("冲突组数", evidence["conflict_groups"]),
        ("冲突项数", evidence["conflict_items"]),
        ("问题行数", evidence["problem_rows"]),
        ("冲突及问题明细条数", detail_formula),
        ("规则版本", task.get("rule_version", "dedupe-rules-v1")),
        ("生成时间", task.get("finished_at") or _now()),
        ("数据来源说明", "仅从一致副本读取；原文件未修改，输出为新文件"),
        ("复核状态", "冲突与问题行待人工确认，去重结果不自动删除原始记录"),
    ]
    _write_summary(summary, rows, task.get("limitations") or [])
    return book


def _replace_file(source, target):
    if os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)


def _save_atomic(book, target):
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.stem}.{uuid4().hex}.tmp.xlsx")
    try:
        book.save(temp)
        _replace_file(temp, target)
    finally:
        temp.unlink(missing_ok=True)


def _build_book(task):
    if task["kind"] == "transfer_review":
        return _build_transfer_book(task)
    if task["kind"] == "dedupe_conflicts":
        return _build_dedupe_book(task)
    raise ReviewError(f"未知任务类型：{task['kind']}")


def _read_summary(book):
    if SUMMARY_SHEET not in book.sheetnames:
        return {}
    sheet = book[SUMMARY_SHEET]
    values = {}
    for row in sheet.iter_rows(min_row=2, max_col=2, values_only=True):
        label, value = (row + (None, None))[:2]
        if label:
            values[str(label).strip()] = value
    return values


def _read_limitations(book):
    if SUMMARY_SHEET not in book.sheetnames:
        return []
    sheet = book[SUMMARY_SHEET]
    found = []
    for row in sheet.iter_rows(min_row=2, max_col=2, values_only=True):
        label, value = (row + (None, None))[:2]
        if str(label or "").strip() == "限制" and value:
            found.append(str(value))
    return found


# ---------------------------------------------------------------------------
# 独立回读核验
# ---------------------------------------------------------------------------


def _compare_template_preserved(task, book):
    snapshot = _template_snapshot(task)
    if snapshot is None:
        return {"template_sheets": 0, "adjustments_preserved": False, "unselected_preserved": True}
    original = load_workbook(snapshot, data_only=False, keep_links=False)
    try:
        names = list(original.sheetnames)
        for name in names:
            if name not in book.sheetnames:
                raise ReviewError(f"回读核对失败：模板工作表“{name}”在输出中缺失。")
            source_sheet, output_sheet = original[name], book[name]
            rows = max(source_sheet.max_row, output_sheet.max_row)
            cols = max(source_sheet.max_column, output_sheet.max_column)
            for row in range(1, rows + 1):
                for column in range(1, cols + 1):
                    first = source_sheet.cell(row=row, column=column).value
                    second = output_sheet.cell(row=row, column=column).value
                    if first != second:
                        cell = f"{get_column_letter(column)}{row}"
                        raise ReviewError(f"回读核对失败：模板工作表“{name}”{cell} 发生变化，未保持原样。")
        return {"template_sheets": len(names),
                "adjustments_preserved": "调整分录" in names,
                "unselected_preserved": True, "template_sheet_names": names}
    finally:
        original.close()


def _verify_transfer(task, book):
    if REVIEW_SHEET not in book.sheetnames:
        raise ReviewError("回读核对失败：缺少异常资金往来复核表。")
    detail = book[REVIEW_SHEET]
    header = [cell.value for cell in detail[1]]
    expected_header = ["序号", "来源行", "交易日期", "付款方", "收款方", "金额", "摘要",
                       "命中规则", "规则说明", "关注点", "复核状态", "资料依据"]
    if header[:len(expected_header)] != expected_header:
        raise ReviewError("回读核对失败：复核表表头与预期不一致。")
    findings = task.get("findings") or []
    rows = []
    for row in detail.iter_rows(min_row=2, values_only=True):
        if row and str(row[0] or "").strip() == "合计":
            continue
        if row and any(value is not None for value in row):
            rows.append(row)
    if len(rows) != len(findings):
        raise ReviewError(f"回读核对失败：复核表笔数 {len(rows)} 与预期 {len(findings)} 不一致。")
    total = Decimal("0.00")
    for index, (row, expected) in enumerate(zip(rows, findings), 1):
        if int(row[0]) != index or int(row[1]) != int(expected["row"]):
            raise ReviewError(f"回读核对失败：第 {index} 行序号或来源行不一致。")
        if str(row[2]) != expected["date"] or str(row[3]) != expected["payer"] or str(row[4]) != expected["payee"]:
            raise ReviewError(f"回读核对失败：第 {index} 行交易要素与来源分析不一致。")
        amount = Decimal(str(row[5])).quantize(Decimal("0.01"))
        if amount != Decimal(expected["amount"]):
            raise ReviewError(f"回读核对失败：第 {index} 行金额与预期不一致。")
        if list(row[7].split("、")) != list(expected["rules"]) or str(row[10]) != "待人工复核":
            raise ReviewError(f"回读核对失败：第 {index} 行规则或复核状态不一致。")
        total += amount
    expected_total = Decimal(task["evidence"]["findings_total"])
    if total != expected_total:
        raise ReviewError(f"回读核对失败：明细金额合计 {total} 与预期 {expected_total} 不一致。")
    last = len(findings) + 1
    total_cell = detail.cell(row=last + 1, column=6).value
    if findings and total_cell != f"=SUM(F2:F{last})":
        raise ReviewError("回读核对失败：复核表合计公式缺失或范围不正确。")
    summary = _read_summary(book)
    for label, expected in (("任务编号", task["task_id"]), ("主体", task["project"].get("subject") or "未提供"),
                            ("期间", task["project"].get("period") or "未指定"),
                            ("TB版本", task["project"].get("tb_version") or "未提供"),
                            ("来源SHA-256", task["source"]["sha256"])):
        if str(summary.get(label, "")) != str(expected):
            raise ReviewError(f"回读核对失败：汇总页“{label}”与预期不一致。")
    if summary.get("原始流水笔数") != task["evidence"]["raw_rows"]:
        raise ReviewError("回读核对失败：原始流水笔数与预期不一致。")
    if summary.get("期间外笔数（未纳入异常统计）") != task["evidence"]["out_of_period_rows"]:
        raise ReviewError("回读核对失败：期间外笔数与预期不一致。")
    if findings:
        if summary.get("命中异常笔数") != f"=COUNTA('{REVIEW_SHEET}'!B2:B{last})":
            raise ReviewError("回读核对失败：命中异常笔数公式不正确。")
        if summary.get("命中异常金额合计") != f"=SUM('{REVIEW_SHEET}'!F2:F{last})":
            raise ReviewError("回读核对失败：命中异常金额合计公式不正确。")
    recorded = _read_limitations(book)
    if recorded != list(task.get("limitations") or []):
        raise ReviewError("回读核对失败：缺凭据与范围限制未完整写入输出。")
    template = _compare_template_preserved(task, book)
    checks = [f"复核表笔数：{len(rows)}", f"明细金额合计：{_format_money(total)}",
              "合计与汇总公式已写入", "来源SHA-256、主体、期间、TB版本一致", "限制说明完整",
              "来源指纹未变化"]
    if task.get("template"):
        checks.append("模板工作表与公式保留：%d 张" % template["template_sheets"])
        if template["adjustments_preserved"]:
            checks.append("调整分录工作表保留")
        checks.append("未选期间与模板原值保留")
    return {"ok": True, "checks": checks, "template": template,
            "rows": len(rows), "total": str(total)}


def _verify_dedupe(task, book):
    if RETAINED_SHEET not in book.sheetnames or CONFLICT_SHEET not in book.sheetnames:
        raise ReviewError("回读核对失败：缺少保留名单或冲突明细工作表。")
    retained_sheet, conflict_sheet = book[RETAINED_SHEET], book[CONFLICT_SHEET]
    retained_rows = [row for row in retained_sheet.iter_rows(min_row=2, values_only=True)
                     if row and any(value is not None for value in row)]
    conflict_rows = [row for row in conflict_sheet.iter_rows(min_row=2, values_only=True)
                     if row and any(value is not None for value in row)]
    evidence = task["evidence"]
    if len(retained_rows) != evidence["unique_records"]:
        raise ReviewError(f"回读核对失败：去重后记录数 {len(retained_rows)} 与预期 {evidence['unique_records']} 不一致。")
    if len(conflict_rows) != evidence["detail_rows"]:
        raise ReviewError(f"回读核对失败：冲突明细条数 {len(conflict_rows)} 与预期 {evidence['detail_rows']} 不一致。")
    for index, row in enumerate(retained_rows, 1):
        if int(row[0]) != index or not str(row[2] or "").strip():
            raise ReviewError(f"回读核对失败：保留名单第 {index} 行序号或姓名异常。")
    summary = _read_summary(book)
    for label, expected in (("任务编号", task["task_id"]),
                            ("来源SHA-256", task["source"]["sha256"]),
                            ("原始记录数", evidence["raw_rows"]),
                            ("冲突组数", evidence["conflict_groups"]),
                            ("冲突项数", evidence["conflict_items"]),
                            ("问题行数", evidence["problem_rows"])):
        if summary.get(label) != expected:
            raise ReviewError(f"回读核对失败：汇总页“{label}”与预期不一致。")
    if evidence["unique_records"]:
        formula = f"=COUNTA('{RETAINED_SHEET}'!C2:C{len(retained_rows) + 1})"
        if summary.get("去重后记录数") != formula:
            raise ReviewError("回读核对失败：去重后记录数公式不正确。")
    if evidence["detail_rows"]:
        formula = f"=COUNTA('{CONFLICT_SHEET}'!D2:D{len(conflict_rows) + 1})"
        if summary.get("冲突及问题明细条数") != formula:
            raise ReviewError("回读核对失败：冲突明细计数公式不正确。")
    if _read_limitations(book) != list(task.get("limitations") or []):
        raise ReviewError("回读核对失败：限制说明未完整写入输出。")
    checks = [f"去重后记录数：{len(retained_rows)}", f"冲突及问题明细条数：{len(conflict_rows)}",
              "计数公式已写入", "来源SHA-256一致", "限制说明完整", "来源指纹未变化"]
    return {"ok": True, "checks": checks, "rows": len(retained_rows), "conflicts": len(conflict_rows)}


def verify_output(task, output_path=None):
    """独立重新打开已写出的文件并核对；不改动文件。"""
    target = output_path or (task.get("artifact") or {}).get("path")
    if not target:
        raise ReviewError("回读核对失败：未指定输出文件。")
    path = Path(target)
    if not path.is_file():
        raise ReviewError("回读核对失败：输出文件不存在。")
    book = load_workbook(path, data_only=False, keep_links=False)
    try:
        if task["kind"] == "transfer_review":
            result = _verify_transfer(task, book)
        else:
            result = _verify_dedupe(task, book)
        return result
    finally:
        book.close()


# ---------------------------------------------------------------------------
# 检查点与任务视图
# ---------------------------------------------------------------------------


def _tasks_dir(checkpoint_dir):
    return Path(checkpoint_dir) / "tasks"


def _snapshots_dir(checkpoint_dir):
    return Path(checkpoint_dir) / "snapshots"


def _task_file(checkpoint_dir, task_id):
    return _tasks_dir(checkpoint_dir) / f"{task_id}.json"


def _compute_task_id(kind, source, output, template, project):
    payload = [kind, source["path"], source["sha256"],
               template["sha256"] if template else "",
               str(output), project.get("subject", ""), project.get("period", ""),
               project.get("tb_version", ""), project.get("subject_id", ""),
               project.get("ledger_digest", ""), template["path"] if template else ""]
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _plan_entries(kind):
    if kind == "transfer_review":
        return [
            {"key": "source", "title": "读取授权范围、主体、期间、TB版本与来源指纹，生成一致副本", "status": "pending"},
            {"key": "analyze", "title": "从一致副本读取流水并执行本地异常规则筛查，保存证据与限制", "status": "pending"},
            {"key": "confirm", "title": "展示计划与线索，等待确认写入输出文件", "status": "pending"},
            {"key": "write", "title": "生成新文件，保留模板、公式、调整分录与未选期间", "status": "pending"},
            {"key": "verify", "title": "独立重新打开输出文件核对笔数、金额、公式、来源与模板", "status": "pending"},
        ]
    return [
        {"key": "source", "title": "读取授权范围、主体、期间、TB版本与来源指纹，生成一致副本", "status": "pending"},
        {"key": "analyze", "title": "从一致副本读取表格，识别列并去重、标出冲突与问题行", "status": "pending"},
        {"key": "confirm", "title": "展示列映射与冲突线索，等待确认写入输出文件", "status": "pending"},
        {"key": "write", "title": "生成新文件，写入保留名单、冲突明细与汇总", "status": "pending"},
        {"key": "verify", "title": "独立重新打开输出文件核对条数、冲突、公式与来源", "status": "pending"},
    ]


def _step(task, key):
    return next((item for item in task["plan"] if item["key"] == key), None)


def _mark(task, key, status, evidence=None, error=""):
    item = _step(task, key)
    if item is None:
        return
    item["status"] = status
    if evidence is not None:
        item["evidence"] = evidence
    if error:
        item["error"] = error
    else:
        item.pop("error", None)


def _format_plan_text(task):
    project = task["project"]
    lines = [
        "执行计划：",
        f"- 授权范围：授权目录 {task['authorization']['root']}；仅读取来源与模板的一致副本，不修改原文件。",
        f"- 来源：{task['source']['name']}（SHA-256 {task['source']['sha256'][:16]}…）",
    ]
    if task.get("template"):
        lines.append(f"- 模板：{task['template']['name']}（SHA-256 {task['template']['sha256'][:16]}…），输出保留全部模板表、公式、调整分录与未选期间。")
    lines.append(f"- 主体：{project.get('subject') or '未提供'}；期间：{project.get('period') or '未指定'}；"
                 f"TB版本：{project.get('tb_version') or '未提供'}")
    labels = {"pending": "待执行", "done": "已完成", "failed": "失败", "stale": "已失效"}
    for index, item in enumerate(task["plan"], 1):
        lines.append(f"{index}. [{labels.get(item['status'], item['status'])}] {item['title']}")
    return "\n".join(lines)


def _task_message(task):
    status = task.get("status")
    if status == "awaiting_confirmation":
        pending = task.get("pending") or {}
        return pending.get("message") or f"已完成读取与核对，等待确认后写入 {task['output']['name']}。"
    if status == "blocked":
        return task.get("error") or "任务受阻，未写入输出文件。"
    if status == "stale":
        return task.get("error") or "来源已变化，已停止本次取数，请重新复核。"
    if status == "done":
        artifact = task.get("artifact") or {}
        return f"已完成并独立回读核对，产物：{Path(artifact.get('path', '')).name}。"
    return task.get("error") or status or ""


def _view(task):
    view = json.loads(json.dumps(task, ensure_ascii=False, default=str))
    view["plan_text"] = _format_plan_text(task)
    view["message"] = _task_message(task)
    return view


def _save(checkpoint_dir, task):
    task["updated_at"] = _now()
    agent_checkpoints.save_task(_task_file(checkpoint_dir, task["task_id"]), task)
    return task


def find_tasks(checkpoint_dir=None, *, output_name=None, task_id=None, kind=None):
    """查找检查点；返回按更新时间倒序的任务记录路径列表。"""
    directory = Path(checkpoint_dir) if checkpoint_dir else default_checkpoint_dir()
    found = []
    for path in sorted(_tasks_dir(directory).glob("*.json")):
        if task_id and path.stem != task_id:
            continue
        try:
            task = agent_checkpoints.load_task(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if kind and task.get("kind") != kind:
            continue
        if output_name and Path(task.get("output", {}).get("path", "")).name != output_name:
            continue
        found.append((task.get("updated_at", ""), path, task))
    found.sort(key=lambda item: item[0], reverse=True)
    return [(path, task) for _, path, task in found]


def _source_ok(record):
    if not record:
        return True
    snapshot = Path(record.get("snapshot", ""))
    try:
        if not snapshot.is_file() or _sha256_file(snapshot) != record.get("sha256"):
            return False
        current = _read_consistent(record["path"])[1]
    except (ReviewError, OSError):
        return False
    return current["sha256"] == record.get("sha256")


def _check_sources(task):
    if not _source_ok(task.get("source")):
        raise StaleSourceError("来源文件已变化或被移动，已停止本次取数与写入，请重新核对后再运行。")
    if not _source_ok(task.get("template")):
        raise StaleSourceError("模板文件已变化或被移动，已停止本次写入，请重新核对模板后再运行。")


def _run_analyze(task):
    snapshot = task["source"]["snapshot"]
    started = _now()
    try:
        if task["kind"] == "transfer_review":
            result = _analyze_transfer(snapshot, task["project"], task.get("options") or {})
        else:
            result = _analyze_dedupe(snapshot, task["project"], task.get("options") or {})
    except StaleSourceError:
        raise
    except ReviewError as exc:
        _mark(task, "analyze", "failed", error=str(exc))
        task["status"] = "blocked"
        task["error"] = str(exc)
        task["pending"] = None
        return False
    task["columns"] = result["columns"]
    task["evidence"] = result["evidence"]
    task["limitations"] = result["limitations"]
    task["rule_version"] = result["rule_version"]
    if task["kind"] == "transfer_review":
        task["findings"] = result["findings"]
    else:
        task["retained"] = result["retained"]
        task["conflicts"] = result["conflicts"]
        task["problems"] = result["problems"]
    task["steps_run"]["analyze"] = task["steps_run"].get("analyze", 0) + 1
    _mark(task, "analyze", "done", evidence=task["evidence"])
    task["analysis_started_at"] = started
    return True


def _existing_artifact_valid(task, output):
    if not output.is_file():
        return False
    try:
        book = load_workbook(output, data_only=False, keep_links=False)
        try:
            summary = _read_summary(book)
            if str(summary.get("任务编号", "")) != task["task_id"]:
                return False
            if str(summary.get("来源SHA-256", "")) != task["source"]["sha256"]:
                return False
            if task["kind"] == "transfer_review":
                _verify_transfer(task, book)
            else:
                _verify_dedupe(task, book)
        finally:
            book.close()
        return True
    except Exception:
        return False


def _write_and_verify(task, checkpoint_dir):
    output = Path(task["output"]["path"])
    try:
        _check_sources(task)
    except StaleSourceError as exc:
        task["status"] = "stale"
        task["error"] = str(exc)
        task["pending"] = None
        _step(task, "write")["status"] = "stale"
        _save(checkpoint_dir, task)
        return task

    # 失败重试前先看实际产物：若已存在且是本次任务生成的完整文件，直接采用，不重复写入。
    if output.exists():
        if _existing_artifact_valid(task, output):
            task["artifact"] = {"path": str(output), "sha256": _sha256_file(output),
                                "size": output.stat().st_size}
            _mark(task, "write", "done", evidence={"reused_existing": True})
            task["steps_run"].setdefault("write", 0)
            task["pending"] = None
        elif str((task.get("artifact") or {}).get("path", "")) == str(output):
            task["status"] = "stale"
            task["error"] = "输出文件在写入后发生变化，已停止，请核对文件后重新运行。"
            _step(task, "write")["status"] = "failed"
            _step(task, "write")["error"] = task["error"]
            _save(checkpoint_dir, task)
            return task
        else:
            task["status"] = "blocked"
            task["error"] = "输出文件已存在且不是本次任务产物，未覆盖；如文件正被占用，请关闭后确认实际内容再重试。"
            task["pending"] = {"kind": "retry_write", "message": task["error"]}
            _step(task, "write")["status"] = "failed"
            _step(task, "write")["error"] = task["error"]
            _save(checkpoint_dir, task)
            return task

    if _step(task, "write")["status"] != "done":
        task["steps_run"]["write"] = task["steps_run"].get("write", 0) + 1
        _step(task, "write")["attempts"] = task["steps_run"]["write"]
        try:
            book = _build_book(task)
            try:
                _save_atomic(book, output)
            finally:
                book.close()
        except PermissionError:
            task["steps_run"]["write_failures"] = task["steps_run"].get("write_failures", 0) + 1
            task["status"] = "blocked"
            task["error"] = "输出文件被占用或不可写，未覆盖原文件；请关闭占用程序后重试。"
            task["pending"] = {"kind": "retry_write", "message": task["error"]}
            _step(task, "write")["status"] = "failed"
            _step(task, "write")["error"] = task["error"]
            task["write_inspection"] = {
                "target_after_failure": output.exists(),
                "target_is_task_artifact": bool(output.exists() and _existing_artifact_valid(task, output)),
                "temp_cleaned": not any(output.parent.glob(f".{output.stem}.*.tmp.xlsx")),
            }
            _save(checkpoint_dir, task)
            return task
        except ReviewError as exc:
            task["status"] = "blocked"
            task["error"] = str(exc)
            task["pending"] = None
            _step(task, "write")["status"] = "failed"
            _step(task, "write")["error"] = str(exc)
            _save(checkpoint_dir, task)
            return task
        except OSError:
            task["status"] = "blocked"
            task["error"] = "写入输出文件失败，请检查输出目录权限后重试；原文件未修改。"
            task["pending"] = {"kind": "retry_write", "message": task["error"]}
            _step(task, "write")["status"] = "failed"
            _step(task, "write")["error"] = task["error"]
            _save(checkpoint_dir, task)
            return task
        _mark(task, "write", "done", evidence={"path": str(output), "reused_existing": False})
        task["pending"] = None
        _save(checkpoint_dir, task)

    # 写入后再次核对来源未变，再独立回读。
    try:
        _check_sources(task)
        verification = verify_output(task, output)
    except StaleSourceError as exc:
        task["status"] = "stale"
        task["error"] = str(exc)
        _step(task, "verify")["status"] = "stale"
        _save(checkpoint_dir, task)
        return task
    except (ReviewError, OSError, ValueError, KeyError, TypeError) as exc:
        task["status"] = "error"
        task["error"] = str(exc) or "回读核对未通过"
        _step(task, "verify")["status"] = "failed"
        _step(task, "verify")["error"] = task["error"]
        _save(checkpoint_dir, task)
        return task
    task["verification"] = verification
    _mark(task, "verify", "done", evidence={"checks": verification["checks"]})
    task["artifact"] = {"path": str(output), "sha256": _sha256_file(output),
                        "size": output.stat().st_size}
    task["status"] = "done"
    task["finished_at"] = _now()
    task["pending"] = None
    task["steps_run"]["verify"] = task["steps_run"].get("verify", 0) + 1
    task["error"] = ""
    _save(checkpoint_dir, task)
    return task


def start_review(kind, source_path, output_path, *, template_path=None, project=None,
                 authorized_root=None, options=None, checkpoint_dir=None,
                 pause_before_write=False, confirm=False, now=None):
    """创建或复用复核任务；暂停后由 resume_review 继续。"""
    options = dict(options or {})
    directory = Path(checkpoint_dir) if checkpoint_dir else default_checkpoint_dir()
    try:
        if kind not in {"transfer_review", "dedupe_conflicts"}:
            raise ReviewError("未知核对任务类型。")
        root, source, output, template = _validate_paths(
            source_path, output_path, template_path, authorized_root)
        project = _clean_project(project)
        source_blob, source_meta = _read_consistent(source)
        template_blob = template_meta = None
        if template is not None:
            template_blob, template_meta = _read_consistent(template)
        source_record = {"path": str(source), "name": source.name, **source_meta}
        template_record = ({"path": str(template), "name": template.name, **template_meta}
                           if template is not None else None)
        task_id = _compute_task_id(kind, source_record, output, template_record, project)
        checkpoint = _task_file(directory, task_id)
        if checkpoint.is_file():
            existing = agent_checkpoints.load_task(checkpoint)
            if existing.get("status") == "done":
                return resume_review(checkpoint)
            if confirm:
                return resume_review(checkpoint, confirmed=True)
            return _view(existing)

        snapshots = _snapshots_dir(directory)
        source_snapshot = snapshots / f"{task_id}-source.xlsx"
        snapshots.mkdir(parents=True, exist_ok=True)
        _write_blob(source_snapshot, source_blob)
        source_record["snapshot"] = str(source_snapshot)
        if template is not None:
            template_snapshot = snapshots / f"{task_id}-template.xlsx"
            _write_blob(template_snapshot, template_blob)
            template_record["snapshot"] = str(template_snapshot)
        created_at = now or _now()
        task = {
            "version": TASK_VERSION, "task_id": task_id, "kind": kind, "status": "running",
            "created_at": created_at, "updated_at": created_at, "finished_at": "",
            "authorization": {"root": str(root), "scope": ["read_source", "write_output"],
                              "template_provided": template is not None},
            "project": project, "source": source_record, "template": template_record,
            "output": {"path": str(output), "name": output.name},
            "options": options, "plan": _plan_entries(kind), "steps_run": {},
            "columns": {}, "evidence": {}, "limitations": [], "pending": None,
            "findings": [], "retained": [], "conflicts": [], "problems": [],
            "artifact": None, "verification": None, "error": "",
        }
        _mark(task, "source", "done", evidence={
            "authorized_root": str(root), "source_sha256": source_record["sha256"],
            "template_sha256": (template_record or {}).get("sha256", ""),
            "consistent_copy": True})
        _save(directory, task)

        if not _run_analyze(task):
            _save(directory, task)
            return _view(task)
        _save(directory, task)

        if pause_before_write and not confirm:
            task["status"] = "awaiting_confirmation"
            _step(task, "confirm")["status"] = "pending"
            if kind == "transfer_review":
                detail = (f"已读取 {task['evidence']['raw_rows']} 笔流水，期间内外分别 "
                          f"{task['evidence']['in_period_rows']}/{task['evidence']['out_of_period_rows']} 笔，"
                          f"命中异常线索 {task['evidence']['findings']} 笔。")
            else:
                detail = (f"已读取 {task['evidence']['raw_rows']} 条记录，去重后 "
                          f"{task['evidence']['unique_records']} 条，冲突/问题明细 "
                          f"{task['evidence']['detail_rows']} 条。")
            task["pending"] = {
                "kind": "confirm_write", "output": str(output),
                "message": detail + f" 确认后将写入 {output.name}（不修改来源与模板），请回复确认或稍后继续。",
            }
            _save(directory, task)
            return _view(task)

        _step(task, "confirm")["status"] = "done"
        task["status"] = "running"
        _save(directory, task)
        result = _write_and_verify(task, directory)
        return _view(result)
    except StaleSourceError as exc:
        return _error_view(kind, str(exc), status="stale", directory=directory, output=output_path)
    except (ReviewError, OSError) as exc:
        return _error_view(kind, str(exc), status="blocked", directory=directory, output=output_path)


def _write_blob(path, blob):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temp.write_bytes(blob)
    _replace_file(temp, path)


def _error_view(kind, message, *, status, directory=None, output=None):
    task = {
        "version": TASK_VERSION, "task_id": "", "kind": kind, "status": status,
        "project": {}, "source": {}, "template": None,
        "output": {"path": str(output or ""), "name": Path(output).name if output else ""},
        "authorization": {}, "plan": [], "steps_run": {}, "columns": {}, "evidence": {},
        "limitations": [message], "pending": None, "findings": [], "retained": [],
        "conflicts": [], "problems": [], "artifact": None, "verification": None,
        "error": message, "updated_at": _now(),
    }
    task["plan_text"] = "执行计划未开始：" + message
    task["message"] = message
    return task


def matches_scope(task, root, project):
    root = Path(root).resolve()
    if task.get("project") != _clean_project(project):
        return False
    if Path(task["authorization"]["root"]).resolve() != root:
        return False
    return all(Path(task[key]["path"]).resolve().parent == root
               for key in ("source", "output", "template") if task.get(key))


def resume_review(checkpoint_path, *, confirmed=False, now=None, root=None, project=None):
    """从检查点继续；已完成的步骤不重复执行，写入前核对实际产物与来源。"""
    path = Path(checkpoint_path)
    directory = path.parent.parent
    try:
        with agent_checkpoints.claim_file(path):
            task = agent_checkpoints.load_task(path)
            if root is not None and not matches_scope(task, root, project):
                raise ValueError("项目或授权目录已变化")
            if task.get("status") == "done":
                artifact = task.get("artifact") or {}
                output = Path(artifact.get("path", ""))
                if output.is_file() and _sha256_file(output) == artifact.get("sha256"):
                    view = _view(task)
                    view["reused"] = True
                    return view
                task["status"] = "stale"
                task["error"] = "已完成任务的产物已缺失或发生变化，请重新运行并复核。"
                _save(directory, task)
                return _view(task)
            if task.get("status") in {"stale", "error"}:
                return _view(task)
            status = task.get("status")
            if status == "awaiting_confirmation" and not confirmed:
                return _view(task)
            if status == "blocked" and task.get("pending", {}).get("kind") == "retry_write" and not confirmed:
                return _view(task)
            if (_step(task, "analyze") or {}).get("status") != "done":
                return _view(task)
            try:
                _check_sources(task)
            except StaleSourceError as exc:
                task["status"] = "stale"
                task["error"] = str(exc)
                task["pending"] = None
                for key in ("analyze", "write", "verify"):
                    if _step(task, key) and _step(task, key)["status"] == "pending":
                        _step(task, key)["status"] = "stale"
                _save(directory, task)
                return _view(task)
            if _step(task, "confirm"):
                _mark(task, "confirm", "done")
            task["status"] = "running"
            task["pending"] = None
            task["error"] = ""
            _save(directory, task)
            result = _write_and_verify(task, directory)
            return _view(result)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        return _error_view("unknown", f"无法继续任务：{exc}", status="error")


def describe_task(task):
    """生成给对话/工具结果使用的可读摘要。"""
    lines = [task.get("plan_text", "")]
    status = task.get("status")
    if status == "awaiting_confirmation":
        lines.append("\n待确认：" + (task.get("message") or ""))
    elif status == "done":
        lines.append("\n状态：已完成；" + "；".join((task.get("verification") or {}).get("checks", [])))
        artifact = task.get("artifact") or {}
        lines.append(f"产物：{artifact.get('path', '')}（SHA-256 {artifact.get('sha256', '')[:16]}…）")
    elif status in {"blocked", "stale", "error"}:
        lines.append("\n状态：" + {"blocked": "受阻", "stale": "来源变化，需重新复核",
                                   "error": "核对未通过"}.get(status, status) + "：" + (task.get("message") or ""))
    if task.get("limitations") and status == "done":
        lines.append("限制：" + "；".join(task["limitations"]))
    return "\n".join(line for line in lines if line)
