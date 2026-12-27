"""只读年度序时账，从可追溯的原行提出待复核线索。"""
from collections import Counter, defaultdict
from html import escape
import json
import re

from . import paper_sheets, sampling
from .models import AuxiliaryBalanceRow, PaperData


_PERIOD = re.compile(r"(?<!\d)((?:19|20|21)\d{2})\s*[年./-]\s*(1[012]|0?[1-9])(?:月|[./-]|(?!\d))")
_REVERSAL = re.compile("冲回|冲销|红冲|退货|退款|更正|转回|重分类")
_RECURRING = re.compile("折旧|摊销|房租|租金|工资|社保|电费|水费|利息|物业费|服务费")
_EQUIPMENT = re.compile(r"(?:购入|购置|采购|购买|新购).{0,16}(?:设备|机器|机床|车辆|生产线|仪器|服务器)")
_LIFETIME = re.compile(r"(?:使用年限|使用寿命|使用期|折旧年限|可用)\s*[:：为约]?\s*(\d+)\s*年")
_CURRENT = ("应收账款", "应付账款", "预收账款", "预付账款", "其他应收款", "其他应付款")
_PL = ("收入", "成本", "费用", "支出", "税金及附加")
_BUSINESS = re.compile(
    "银行手续费|银行结息|存款利息|贷款利息|计提折旧|计提工资|发放工资|销售回款|客户回款|"
    "收回货款|收到货款|支付货款|采购入库|原材料入库|销售出库|确认收入|确认销售收入|"
    "确认服务收入|结转销售成本|办公用品|办公费|差旅费|业务招待费|广告费|宣传费|运费|"
    "房租|物业费|水电费|研发领料|生产领料")


def _parties(source, rows):
    labels = defaultdict(set)
    if isinstance(source, PaperData):
        aux = source.auxiliary
    else:
        aux = (AuxiliaryBalanceRow(code, "", "excel", "", str(n), label)
               for code, values in source.auxiliary.items() for n, label, _ in values)
    for item in aux:
        label = paper_sheets.party_label(item)
        if label:
            labels[item.account_code].add(label)
    for row in rows:
        if row.level > 1 and (row.path or "").startswith(_CURRENT) and not labels[row.code]:
            if re.search("公司$|合作社$|客户.{1,}|供应商.{1,}", row.name):
                labels[row.code].add(row.name)
    # 一个科目对应多户时，余额表不能证明某一分录实际挂在哪一户。
    return {code: next(iter(names)) for code, names in labels.items() if len(names) == 1}


def _cutoff(summary, year, month):
    periods = {(int(y), int(m)) for y, m in _PERIOD.findall(summary)}
    if len(periods) == 1:
        y, m = next(iter(periods))
        if y != year or (m != month and re.search("所属|归属|服务期|验收|交付|签收|完工", summary)):
            return f"摘要涉及 {y}-{m:02d}，入账期间 {year}-{month:02d}"
    if not periods and re.search("次年|明年|下年度|上年度|上年12月|去年12月", summary):
        return f"摘要涉及其他年度，入账期间 {year}-{month:02d}"
    return ""


def scan(source, rows, year):
    journal = source.journal if isinstance(source, PaperData) else source.entries
    complete = bool(journal) and getattr(journal, "complete", True)
    vouchers = defaultdict(list)
    for line in journal or ():
        if line.voucher:
            vouchers[line.month, line.voucher].append(line)
    paths = {r.code: r.path or r.name for r in rows}
    roots = {code: path.split("/")[0] for code, path in paths.items()}
    profit = {r.code for r in rows if r.is_profit_loss or roots[r.code].endswith(_PL)}
    parties = _parties(source, rows)
    aliases = defaultdict(set)
    for name in set(parties.values()):
        for alias in (name, re.sub(r"^[A-Za-z0-9._-]+\s+", "", name)):
            if len(alias) >= 3:
                aliases[alias].add(name)
    lookup = {a: next(iter(v)) for a, v in aliases.items() if len(v) == 1}
    matcher = re.compile("|".join(map(re.escape, sorted(lookup, key=len, reverse=True)))) if lookup else None
    findings, seen = [], {}
    numbers, recurring, postings = defaultdict(dict), defaultdict(dict), defaultdict(list)

    def add(kind, lines, evidence, next_step, **extra):
        first = lines[0]
        affected = sorted({parties[l.code] for l in lines if l.code in parties and roots.get(l.code) in _CURRENT}
                          | set(extra.pop("mentioned", ())))
        findings.append(dict(kind=kind, parties=affected, month=first.month, date=first.date, voucher=first.voucher,
                             lines=[l.line for l in lines], evidence=evidence, next_step=next_step,
                             entries=[dict(code=l.code, path=paths.get(l.code, ""), summary=l.summary,
                                           debit=str(l.debit or 0), credit=str(l.credit or 0)) for l in lines],
                             **extra))

    for (month, voucher), lines in sorted(vouchers.items(), key=lambda pair: pair[1][0].date):
        number = re.fullmatch(r"(.*?)([0-9]{1,16})号?", voucher)
        if complete and number:
            numbers[month, number[1]][int(number[2])] = lines
        summary = " · ".join(dict.fromkeys(l.summary.strip() for l in lines if l.summary.strip()))
        if not summary or any(sampling.is_profit_closing(l) for l in lines) or _REVERSAL.search(summary):
            continue
        if any((l.debit or 0) < 0 or (l.credit or 0) < 0 for l in lines):
            continue
        if complete and len(lines) >= 2:
            # 同日整张凭证相同，或跨日且摘要含长单据编号，才提示重复。
            day = "" if re.search(r"(?:发票|票号|单号|流水|单据|[A-Za-z]{2,})[号：: -]*\d{5,}", summary) else lines[0].date
            key = day, tuple(sorted((l.code, l.debit or 0, l.credit or 0, l.summary.strip()) for l in lines))
            if key in seen:
                prior = seen[key]
                add("疑似重复入账", lines, f"与 {prior.date} {prior.voucher} 的摘要、科目及借贷金额逐行相同",
                    "比对原始单号及银行流水，排除同额的不同交易。", related_voucher=prior.voucher,
                    related_month=prior.month, related_line=prior.line)
            else:
                seen[key] = lines[0]
        pl = [l for l in lines if l.code in profit]
        if pl:
            reason = _cutoff(summary, year, month)
            if reason:
                add("疑似跨期", lines, reason, "核对签收、验收、服务期间和期后冲回记录。")
            life = _LIFETIME.search(summary)
            expenses = [l for l in pl if l.debit and roots[l.code].endswith("费用")]
            if (expenses and life and int(life[1]) > 1 and _EQUIPMENT.search(summary)
                    and not re.search("租赁|维修|维保|保养|耗材|配件|备件|租用|修理", summary)
                    and not any(roots.get(l.code) in ("固定资产", "在建工程") for l in lines)):
                add("设备购置计入费用", lines,
                    f"购置摘要注明使用 {life[1]} 年，借记{'、'.join(paths[l.code] for l in expenses)}",
                    "调取采购合同、验收记录及资产卡片，核对资本化政策、启用日和折旧。")
        if matcher and not re.search("代付|代收|转户|抵账|抵销|对冲|转让", summary):
            mentioned = {lookup[m] for m in matcher.findall(summary)}
            booked = {parties[l.code] for l in lines if l.code in parties and paths.get(l.code, "").startswith(_CURRENT)}
            if len(mentioned) == len(booked) == 1 and mentioned != booked:
                add("客商不符", lines, f"摘要指向 {next(iter(mentioned))}，往来科目对应 {next(iter(booked))}",
                    "比对合同主体、收付款户名及代收代付协议。", mentioned=mentioned)
        if complete:
            concepts = set(_BUSINESS.findall(summary))
            if len(concepts) == 1 and all(l.code in roots for l in lines):
                # 同一业务、同一对方科目组合，比较另一侧的一级科目。
                debit = tuple(sorted({roots[l.code] for l in lines if l.debit}))
                credit = tuple(sorted({roots[l.code] for l in lines if l.credit}))
                concept = concepts.pop()
                if len(debit) == 1 and credit:
                    postings[concept, "借", credit].append((debit[0], lines))
                if len(credit) == 1 and debit:
                    postings[concept, "贷", debit].append((credit[0], lines))
            for line in pl:
                match = _RECURRING.search(line.summary)
                if match and line.debit:
                    recurring[line.code, match[0]].setdefault(month, []).append((line.debit, lines))
            if re.search("收回货款|收到货款|销售回款|收回欠款|客户回款", summary):
                if any(paths.get(l.code, "").startswith("银行存款") and l.credit for l in lines):
                    add("收付方向不符", lines, "摘要为收款，银行存款记在贷方", "复核银行回单方向和原凭证。")
            elif re.search("支付货款|付供应商|付采购款|支付工资|发放工资", summary):
                if any(paths.get(l.code, "").startswith("银行存款") and l.debit for l in lines):
                    add("收付方向不符", lines, "摘要为付款，银行存款记在借方", "复核银行回单方向和原凭证。")
    for (concept, side, contra), group in postings.items():
        counts = Counter(name for name, _ in group)
        if len(counts) < 2:
            continue
        common, n = counts.most_common(1)[0]
        if n >= 9 and n >= .9 * len(group):
            for name, lines in group:
                if name != common:
                    add("科目使用异常", lines,
                        f"摘要含“{concept}”、对方为{'、'.join(contra)}的 {len(group)} 张凭证中，"
                        f"{n} 张{side}记{common}，本张{side}记{name}",
                        "核对业务实质、受益部门与科目归属，排除合理的分类差异。")
    for (month, prefix), series in numbers.items():
        ordered = sorted(series)
        for a, b in zip(ordered, ordered[1:]):
            if 1 < b - a <= 11 and len(ordered) >= 4 and len(ordered) / (ordered[-1] - ordered[0] + 1) >= .8:
                missing = list(range(a + 1, b))
                add("凭证断号", series[b], f"{month} 月 {prefix} 在 {a} 与 {b} 之间缺号 " + "、".join(map(str, missing)),
                    "核对作废清单和导出范围，断号不能单独证明漏账。", missing_numbers=missing, prefix=prefix)
    for (code, word), series in recurring.items():
        if len(series) < 10 or len(series) == 12:
            continue
        # 缺两个月时要求年内首尾连续覆盖、每月单笔且等额，减少季节性业务误报。
        if len(series) == 10 and (1 not in series or 12 not in series
                or any(len(v) != 1 for v in series.values()) or len({v[0][0] for v in series.values()}) != 1):
            continue
        for missing in sorted(set(range(1, 13)) - series.keys()):
            nearest = min(series, key=lambda m: (abs(m - missing), m))
            add("按月业务缺口", series[nearest][0][1],
                f"{paths[code]} 的{word}在 {len(series)} 个月有借方记录，{missing} 月未见",
                "定位为相邻月凭证，检查合同、计提表及合并入账情况。", missing_month=missing)
    return dict(year=year, complete=complete, entries=len(journal or ()), vouchers=len(vouchers), findings=findings)


def export(folder, source, rows, year):
    result = scan(source, rows, year)
    findings = result["findings"]
    (folder / "异常线索.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    scope = "全年" if result["complete"] else "已读范围（序时账缺失或截断，未查断号、按月缺口及整张重复）"
    counts = Counter(item["kind"] for item in findings)
    summary = f"{scope} {result['vouchers']:,} 张凭证，{len(findings)} 条待核线索"
    if counts:
        summary += "（" + "、".join(f"{k} {v}" for k, v in counts.items()) + "）"
    html = ['<!doctype html><meta charset="utf-8"><title>异常线索</title><style>'
            'body{font:16px/1.7 Microsoft YaHei,sans-serif;margin:4% auto;width:92%;color:#1d3740}'
            'table{width:100%;border-collapse:collapse}td,th{padding:12px;text-align:left;vertical-align:top;'
            'border-bottom:1px solid #ddd;overflow-wrap:anywhere}th{background:#e5f1ed;position:sticky;top:0}</style>',
            f"<h1>{year} 年度 · 异常线索</h1><p>{summary}</p>",
            "<p>定位为来源行或鼎信诺分录号。线索尚未核实，未自动调整。未入账业务仍需与独立单据核对。</p>",
            "<table><tr><th>线索</th><th>定位</th><th>依据</th><th>原分录</th><th>下一步</th></tr>"]
    for item in findings:
        entries = "<br>".join(escape(f"{l['code']} {l['path']} 借 {l['debit']} 贷 {l['credit']} {l['summary']}")
                               for l in item["entries"])
        ref = f"{item['date']} {item['voucher']} · 行 {', '.join(map(str, item['lines']))}"
        html.append(f"<tr><td>{item['kind']}</td><td>{escape(ref)}</td><td>{escape(item['evidence'])}</td>"
                    f"<td>{entries}</td><td>{escape(item['next_step'])}</td></tr>")
    (folder / "异常线索.html").write_text("".join(html) + "</table>", encoding="utf-8")
    return summary + "，详见《异常线索.html》。", findings
