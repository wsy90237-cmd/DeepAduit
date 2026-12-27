"""从同一企业账表快照交付账面 TB、底稿和未决事项。"""
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import ai, sampling, agent_tools, audit_index, dxn, dxn_paper, excel_source, fields, matching, paper_pack, trial_balance, workbook
from . import voucher_review
from .models import JournalRows, PaperData, ledger_digest, require_writable


def plan(rows, library):
    projects, unknown = agent_tools.report_projects(rows, library, limit=None)
    covered = {a["code"] for item in projects for a in item.get("accounts", ())}
    gaps = []
    for item in unknown:
        code = item["code"]
        children = {row.code for row in rows if row.level == 2 and row.code.startswith(code) and row.path.rpartition("/")[0] == item["name"]}
        if children and children <= covered:
            continue
        gaps.append(f"{code} {item['name']}：未确定报表项目，保留在账面 TB，暂不出册。")
    gaps.extend(f"{item['name']}：{item['error']}" for item in projects if "error" in item)
    return [audit_index.find(library, item["index_no"]) for item in projects if "error" not in item], gaps


def _template(snapshot, folder, gaps):
    scan = fields.scan_template(snapshot.template_path, periods=snapshot.periods, unit=snapshot.unit)
    if scan.digest != snapshot.template_digest:
        raise ValueError("模板已变化，请重新核对。")
    workbook.validate_source_context(scan, (), snapshot.rows)
    issues = workbook.template_context_issues(scan, snapshot.subject.name)
    if issues or any("未识别到金额单位" in w for w in scan.warnings):
        gaps.extend(issues or ["模板单位不明确，请确认后再填列。"])
        return
    results = matching.match_fields(scan.fields, snapshot.rows)
    matching.select_tb_writes(results)
    matching.validate_claims(results)
    for item in results:
        if item.overwrite or item.target.basis != "book":
            item.selected = item.overwrite = False
    pending = [item for item in results if matching.tb_review_item(item, snapshot.rows)]
    if pending:
        gaps.append(f"用户模板有 {len(pending)} 项待核，已有值、审定数和公式保持原样。")
    workbook.export_report(folder / "模板复核.csv", results, subject=snapshot.subject_label, unit=scan.unit,
                           warnings=scan.warnings)
    if any(item.selected for item in results):
        output = folder / ("已填模板" + scan.path.suffix)
        workbook.write_results(scan, results, output, rows=snapshot.rows, source_subject=snapshot.subject)
        for sheet, _, _, title, _, diff in workbook.tb_balance_checks(output, scan):
            if diff is None or workbook.tb_has_gap(diff):
                gaps.append(f"用户模板 {sheet} {title}：" + ("未核验" if diff is None else f"差额 {diff:,.2f} 元"))
    else:
        gaps.append("用户模板无可安全写入的空白字段，已保留复核清单。")


def _dxn_slice(data, accounts):
    codes = tuple(a.code for a in accounts)
    rows = tuple(r for r in data.rows if any(r == a or (
        a.path and r.code.startswith(a.code) and r.path.startswith(a.path + "/")) for a in accounts))
    selected = {r.code for r in rows}
    journal = data.journal
    if journal is not None:
        journal = JournalRows((line for line in journal if line.code in selected), complete=journal.complete)
    return replace(data, codes=codes, rows=rows, journal=journal,
                   auxiliary=tuple(a for a in data.auxiliary if a.account_code in selected),
                   auxiliary_checks=tuple(c for c in data.auxiliary_checks if c["account_code"] in selected))


def _negative(line):
    return (line.debit or 0) < 0 or (line.credit or 0) < 0


def _investigate(source, projects, rows, library, client, *, verify=lambda: None, progress=lambda text: None):
    """模型只选检查项目和方法，行号、金额、命中结果均来自本地。"""
    grouped = {}
    for paper in projects:
        accounts = dxn_paper.group_accounts(rows, paper, lambda c, n: audit_index.resolve(c, n, library)[0])
        if isinstance(source, PaperData):
            lines = _dxn_slice(source, accounts).journal or ()
        else:
            groups = excel_source.journals(source, [r.code for r in accounts], len(source.entries))
            lines = (line for group in groups.values() for line in group)
        # 鼎信诺的分录号可在不同凭证中重复，不能只按行号去重。
        items = list(dict.fromkeys(line for line in lines if not sampling.is_profit_closing(line)))
        if items:
            grouped[paper.index_no] = items
    facts = [{"index": key, "lines": len(items), "december": sum(i.month == 12 for i in items),
              "negative": sum(_negative(i) for i in items)} for key, items in grouped.items()]
    names = {paper.index_no: paper.name for paper in projects}
    actions = {"cutoff": "截止测试", "negative": "红字核查", "sample": "凭证抽查"}
    followup = {"cutoff": "核对原始单据日期与入账期间，补查次年年初记录",
                "negative": "追溯原凭证，核对冲销依据与审批",
                "sample": "按分录金额绝对值选取，核对原始单据与入账金额"}
    results, seen_lines, vouchers, overlaps = {}, set(), set(), set()

    def inspect(index, action):
        lines = grouped[index]
        if action == "cutoff":
            ranked = [item for item, _ in sampling.cutoff(lines, rows[0].year if isinstance(source, PaperData) else source.year, 12, limit=len(lines))]
        elif action == "negative":
            ranked = sorted((i for i in lines if _negative(i)), key=lambda i: -i.amount)
        else:
            ranked = sorted((i for i in lines if i.amount), key=lambda i: -i.amount)
        # 先覆盖不同凭证。另一检查仍可核对同一凭证的其他原行。
        unique = {}
        for item in ranked:
            if item not in seen_lines:
                unique.setdefault((item.month, item.voucher), item)
        if ranked and not unique:
            overlaps.add((index, action))
        keys = sorted(unique, key=vouchers.__contains__)[:3]
        picked = [unique[key] for key in keys]
        seen_lines.update(picked)
        vouchers.update(keys)
        results[index, action] = picked
        return len(picked)

    method = "本地规则"
    interrupted = False
    attempts = responses = 0
    if client and facts and all(re.fullmatch(r"[0-9]+-[0-9]+", key) for key in grouped):
        schema = {"type": "function", "function": {"name": "inspect_entries",
            "description": "选择项目，执行本地凭证检查。可调用多次。",
            "parameters": {"type": "object", "properties": {
                "index": {"type": "string", "enum": list(grouped)},
                "check": {"type": "string", "enum": list(actions)}},
                "required": ["index", "check"], "additionalProperties": False}}}
        messages = [
            {"role": "system", "content": "根据全年分录数、十二月条数及负数条数规划优先检查，红字优先查负数，年末集中优先查截止。"
             "每次收到本机去重后的候选条数 hits（每项最多三条）后复核，零命中时优先补查有分录的其他组合。累计最多五项，不重复。"
             "复核完毕或达到五项时停止调用工具，回复结束。"},
            {"role": "user", "content": json.dumps(facts)}]
        for turn in range(6):
            verify()
            progress(f"正在请模型{'复核候选条数' if results else '选择优先核查项目'} · 第 {turn + 1} 轮")
            try:
                attempts += 1
                reply = client.chat_tools(messages.copy(), [schema])
                responses += 1
            except ai.AIError:
                interrupted = True
                method = "模型复核中断" if results else "模型不可用"
                break
            calls = reply.get("tool_calls") if isinstance(reply, dict) else None
            if calls == [] and results:
                method = "模型已复核候选条数"
                break
            accepted, feedback = [], []
            for call in calls[:5] if isinstance(calls, list) else ():
                if len(results) >= 5:
                    break
                if not isinstance(call, dict) or call.get("name") != "inspect_entries":
                    continue
                args = call.get("arguments")
                if not isinstance(args, dict) or set(args) != {"index", "check"}:
                    continue
                index, action = args["index"], args["check"]
                if (not isinstance(index, str) or not isinstance(action, str)
                        or index not in grouped or action not in actions or (index, action) in results):
                    continue
                hits = inspect(index, action)
                # 重建对话，避免回传模型原文、任意调用编号或额外参数。
                call_id = f"check_{len(results)}"
                accepted.append({"type": "function", "id": call_id, "function": {
                    "name": "inspect_entries", "arguments": json.dumps(args)}})
                feedback.append({"role": "tool", "tool_call_id": call_id,
                                 "content": json.dumps({**args, "hits": hits})})
            if not accepted:
                method = ("模型选项，本地执行，未完成模型复核" if results
                          else "模型未给出有效选项")
                break
            messages.append({"role": "assistant", "content": "", "tool_calls": accepted})
            messages.extend(feedback)
    model_checks = len(results)
    if len(results) < 5 and (not seen_lines or interrupted):
        progress("正在本地筛查红字、年末截止及大额分录")
        for metric, action in (("negative", "negative"), ("december", "cutoff"), ("lines", "sample")):
            ranked = sorted(facts, key=lambda f: -f[metric])
            for fact in ranked[:2]:
                if len(results) >= 5:
                    break
                if fact[metric] and (fact["index"], action) not in results:
                    inspect(fact["index"], action)
    if attempts:
        method = f"模型响应 {responses}/{attempts} 轮，{method}"
        if len(results) > model_checks:
            method += f"，本地规则补查 {len(results) - model_checks} 项"
    elif client:
        method = "无可发送的项目，未调用模型，使用本地规则"
    hits = sum(bool(picked) for picked in results.values())
    notes = [f"优先核查 · {method} · 已查 {len(results)} 项，命中 {hits} 项，选出 {len(seen_lines)} 条分录，"
             f"涉及 {len(vouchers)} 张凭证 · 已剔除明确的损益结转，候选需查原件"]
    for (index, action), picked in results.items():
        refs = "、".join(f"第{i.line}行（{i.date} {i.voucher}，{i.code}，"
                        f"{'借' if i.debit else '贷'}方 {i.debit or i.credit:,.2f} 元）" for i in picked)
        detail = f"{refs}。{followup[action]}。" if refs else "已读范围内未命中"
        if (index, action) in overlaps:
            detail = f"相关原行已在前项列出。{followup[action]}。"
        notes.append(f"{index} {names[index]} · {actions[action]} · {detail}")
    return notes


def run(snapshot, destination, *, progress=lambda text: None, current=lambda: True, provisional=False, client=None,
        highlights=None, review_items=None):
    subject, rows = snapshot.subject, snapshot.rows
    if not isinstance(subject, excel_source.ExcelSubject) or not subject.source_path:
        raise ValueError("请同时提供全年科目余额表和凭证序时簿。")
    progress("正在复核余额表和序时簿的来源版本")
    source = excel_source.reload_source(subject)
    if ledger_digest(source.ledger(subject)) != ledger_digest(rows):
        raise ValueError("科目余额与当前版本不一致，请重新读取。")
    library = snapshot.paper_library or audit_index.bundled()
    projects, gaps = plan(rows, library)
    if source.unmatched:
        codes = sorted({item.code for item in source.unmatched})
        gaps.append(f"余额表未列示 {len(source.unmatched)} 条抵消分录，未纳入抽样。请核对{'、'.join(codes[:5])} 的原始凭证。")
    if provisional:
        from . import excel_suggestions
        choices = json.loads(subject.root_settings)
        pending = excel_suggestions.decisions(source, choices)
        if pending:
            gaps.insert(0, "请核对名称、方向和类别：" + "、".join(
                f"{code} {choices[code][0]}（{choices[code][1]}）" for code in pending) + "。")
        gaps.append("试跑按建议名称和方向汇总，尚未经人工确认。")
    return _deliver(snapshot, destination, source, projects, gaps, library, progress, current, provisional, client, highlights, review_items)


def _voucher_gaps(journal):
    """仅在完整总体上按月、凭证种类和编号检查借贷平衡。"""
    if not journal or not journal.complete:
        return []
    totals, missing = {}, 0
    for line in journal:
        if not line.voucher or (line.debit is None and line.credit is None):
            missing += 1
            continue
        key = (line.month, line.voucher)
        totals[key] = totals.get(key, 0) + (line.debit or 0) - (line.credit or 0)
    gaps = [f"{missing} 条分录缺少凭证号或金额，无法完整核对凭证。"] if missing else []
    for (month, voucher), diff in sorted(totals.items()):
        if diff:
            gaps.append(f"{month} 月 {voucher} 借贷差额 {diff:,.2f} 元，请核对原凭证及分录范围。")
    return gaps


def run_dxn(snapshot, destination, data, *, client=None, progress=lambda text: None, current=lambda: True,
            highlights=None, review_items=None):
    """年度任务复用已读取的一致副本，不逐册重启数据库。"""
    subject, rows = snapshot.subject, snapshot.rows
    if isinstance(subject, excel_source.ExcelSubject) or subject.month != 12:
        raise ValueError("年度核查需要鼎信诺十二月账套。")
    if not rows or tuple(rows) != data.rows or {r.code for r in rows if r.level == 1} != set(data.codes):
        raise ValueError("年度账套快照或一级科目范围不一致，请重新读取。")
    if not subject.ledger_id:
        subject = replace(subject, ledger_id=rows[0].ledger_id)
        snapshot = replace(snapshot, subject=subject)
    identity = (subject.id, subject.ledger_id, subject.year, subject.month)
    if (not subject.ledger_id or any((r.subject_id, r.ledger_id, r.year, r.month) != identity or r.basis != "book"
                                     for r in rows) or Path(data.source_path) != dxn._data_dir(subject.project_path)):
        raise ValueError("年度科目来源与当前主体、账套或期间不一致。")
    library = snapshot.paper_library or audit_index.bundled()
    projects, gaps = plan(rows, library)
    gaps.extend(data.warnings)
    gaps.extend(f"{c['account_code']}：{c['note']}" for c in data.auxiliary_checks if c["status"] != "matched")
    if data.journal is None:
        gaps.append("缺少序时账，未执行凭证抽查。")
    else:
        progress("正在逐张核对凭证借贷平衡")
        gaps.extend(_voucher_gaps(data.journal))
        if not data.journal.complete:
            gaps.append(f"序时账已截断，仅在已读 {len(data.journal)} 条分录中选样。")
        codes = {r.code for r in rows}
        missing = sum(line.code not in codes for line in data.journal)
        if missing:
            gaps.append(f"序时账中有 {missing} 条分录未匹配科目，未纳入抽样。")
    return _deliver(snapshot, destination, data, projects, gaps, library, progress, current, False, client, highlights, review_items)


def _deliver(snapshot, destination, source, projects, gaps, library, progress, current, provisional, client, highlights, review_items):
    subject, rows = snapshot.subject, snapshot.rows
    is_dxn = isinstance(source, PaperData)
    destination = Path(destination).absolute()
    if destination.exists():
        raise FileExistsError("已有同名交付文件夹，请另选位置。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    require_writable(destination.parent)

    def check(*, verify_source=True):
        if not current():
            raise ValueError("项目已切换或任务已停止，本次未交付。")
        if is_dxn and verify_source and not dxn.validate_paper_data_source(source):
            raise ValueError("鼎信诺账套来源已变化，请重新读取。")
        excel_source.verify(subject)
        if snapshot.template_path and fields.file_digest(snapshot.template_path) != snapshot.template_digest:
            raise ValueError("模板在运行期间已变化，请重新核对。")

    def generate_tb():
        tb = trial_balance.generate(folder / "账面TB.xlsx", subject, rows, provisional=provisional)
        return tb, fields.file_digest(tb)

    # 退出时先等 Excel 释放文件，再清理临时目录。用户模板仍串行使用 Excel。
    with TemporaryDirectory(dir=destination.parent, prefix=".audit-") as temp, ThreadPoolExecutor(max_workers=1) as pool:
        folder = Path(temp) / "draft"
        folder.mkdir()
        check()
        progress("逐户核对发生额，重算期初、发生额和期末借贷合计")
        task = pool.submit(generate_tb)
        if not is_dxn:
            source.export_review(folder / "账表核对清单.html")
        if snapshot.template_path:
            task.result()
            progress("核对用户模板并另存可填字段")
            try:
                _template(snapshot, folder, gaps)
            except (ValueError, OSError) as exc:
                gaps.append(f"模板副本未完成：{exc}")
        check(verify_source=False)
        progress("正在检查凭证序号、整张重复、归属期间和往来客商")
        review, findings = voucher_review.export(folder, source, rows, subject.year)
        if findings:
            gaps.insert(0, review)
            if review_items is not None:
                review_items.extend(findings)
        check(verify_source=False)
        progress("按分录分布选择优先检查，定位原始凭证行")
        checks = _investigate(source, projects, rows, library, client, verify=check, progress=progress)
        if not findings:
            checks.append(review)
        if highlights is not None:
            highlights.append(checks[0])
            if not findings:
                highlights.append(review)
            # 同类只展示一笔，缺号或漏月的定位凭证金额不代表缺失金额。
            def priority(item):
                if "missing_month" in item or "missing_numbers" in item:
                    return Decimal(0)
                return sum(abs(Decimal(line["debit"])) for line in item["entries"])

            leading = {}
            for item in sorted(findings, key=priority, reverse=True):
                leading.setdefault(item["kind"], item)
            for item in list(leading.values())[:2]:
                highlights.append(f"先看 · {item['kind']} · {item['date']} {item['voucher']} · {item['evidence']}")
        check(verify_source=False)
        count = 0

        def data_for(paper, accounts):
            nonlocal count
            if task.done():
                task.result()
            count += 1
            progress(f"正在编制 {count}/{len(projects)} · {paper.name}")
            check(verify_source=False)
            if is_dxn:
                data = _dxn_slice(source, accounts)
                if data.journal is not None and data.journal.complete:
                    for label, status, note in dxn_paper._journal_detail_checks(data.rows, accounts, data.journal):
                        if status != "相符":
                            gaps.append(f"{paper.name} · {label}：{note}")
            else:
                data = excel_source._paper_from_snapshot(source, subject, rows, [a.code for a in accounts],
                                                         True, len(source.entries))
            if any(a.is_profit_loss and a.period_amount is None for a in accounts):
                gaps.append(f"{paper.name}：无法独立核实本期损益，保留空缺。")
            return data

        label = subject.name + ("（试跑草稿，科目归属待核）" if provisional else "")
        result = dxn_paper.build_all(folder, subject_label=f"{label} / {subject.year}-12", rows=rows,
            resolve=lambda c, n: audit_index.resolve(c, n, library)[0], papers=projects,
            prepared_by=snapshot.prepared_by, reviewed_by=snapshot.reviewed_by,
            when=datetime.now().strftime("%Y-%m-%d"), procedures_for=paper_pack.procedures, data_for=data_for)
        progress("回读交付文件，复核底稿目录与来源版本")
        tb, digest = task.result()
        if result["papers"] != len(projects) or fields.file_digest(tb) != digest:
            raise ValueError("实际出册数量或 TB 版本与本次任务不符。")
        for path in folder.glob("*.xls*"):
            with ZipFile(path) as book:
                if book.testzip() or "xl/workbook.xml" not in book.namelist():
                    raise ValueError(f"{path.name} 校验失败。")
        fingerprints = source.source_fingerprint if is_dxn else source.fingerprints
        summary = [snapshot.subject_label, f"账面 TB 已核对，生成 {count} 册底稿草稿。",
                   "账面 TB 按一级科目净额列示，调整、审定及证据结论需独立复核。",
                   "鼎信诺损益取自独立发生额，上年账面数未经审定。" if is_dxn else
                   "本期损益只在能识别整张结转损益凭证时计算，上期发生额未提供。",
                   f"账面 TB SHA-256  {digest}", "", "待核事项", *gaps, "", *checks, "",
                   *(["逐册回读", *result["verified"], ""] if result.get("verified") else []),
                   "来源文件", *(f"{Path(path).name}  {sha}" for path, _, _, sha in fingerprints)]
        (folder / "交付说明.txt").write_text("\n".join(summary), encoding="utf-8-sig")
        check()
        folder.rename(destination)
    return destination, count, gaps
