"""企业账表导入前的只读核对清单。"""

from collections import defaultdict
from html import escape
from pathlib import Path

from . import APP_NAME
from .excel_source import needs_review, valid_fingerprint


def _table(headers, rows):
    head = "".join(f"<th>{escape(text)}</th>" for text in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
                   for row in rows)
    return f"<div><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def export_review(source, path):
    path = Path(path)
    if path.suffix.lower() != ".html":
        raise ValueError("请另存为 HTML 文件。")
    paired = len(source.fingerprints) == 2
    suggestions = source.suggestions()
    pending = []
    details = defaultdict(list)
    for code, (name, _) in source.accounts.items():
        details[code[:4]].append(name)
    for code, (name, direction, profit) in suggestions.items():
        if code not in source.names or needs_review(code, name):
            pending.append((code, source.names.get(code, "缺失"), source.root_hint(code) or "—",
                            direction, "损益" if profit else "非损益", "、".join(details[code][:3])))

    entries = source.entries
    vouchers = len({(item.month, item.voucher) for item in entries})
    count = sum(map(len, source.auxiliary.values()))
    scope = (f"序时簿公司列 · {source.company} · {source.year} 年 1–12 月" if paired else
             "仅余额表 · 主体、年度需另行确认，未核对凭证")
    summary = f"{len(suggestions)} 个一级科目　{len(source.accounts)} 个末级科目　{count} 条辅助明细"
    if paired:
        summary += f"　{vouchers} 张凭证　{len(entries)} 条分录"
    title = f"{APP_NAME} · 账表核对清单"
    parts = [f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>{title}</title><style>
body{{font:15px/1.65 'Microsoft YaHei',sans-serif;color:#203c39;margin:4% auto;max-width:1120px;padding:0 22px}}
h1{{font-size:27px}}h2{{font-size:19px;margin-top:32px}}header{{border-top:5px solid #167364}}
strong{{display:block;background:#eaf5f0;padding:14px}}div{{overflow:auto}}
table{{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:9px 12px;text-align:left;border-bottom:1px solid #dae6e2}}th{{background:#eaf1ef}}
tr:nth-child(even){{background:#f7faf9}}aside{{background:#fff4e1;padding:12px;color:#764000}}
footer{{overflow-wrap:anywhere;color:#536666;font-size:12px;margin-top:30px}}
@media print{{div{{overflow:visible}}tr{{break-inside:avoid}}h2{{break-after:avoid}}body{{padding:0}}}}
</style><body><header><h1>{title}</h1><p>{escape(scope)}</p></header>
<strong>{summary}</strong><p>余额表借贷合计及期初至期末变动核对一致。辅助明细只核对净额与发生额，不重复加总。</p>"""]
    if paired:
        parts.append("<p>凭证逐张借贷平衡。余额表所列末级科目的全年借、贷发生额与序时簿逐科目一致。"
                     "余额表无独立公司和年度列，请对照原始导出范围确认主体与期间。</p>")
    coverage = f"余额表未列示分录 {len(source.unmatched)} 条。" if paired else "未提供凭证，无法判断未列示分录。"
    parts.append(f"<aside>需核对 {len(pending)} 个一级科目。{coverage}"
                 "本清单记录导入前检查，金额单位为人民币元。未确认科目映射，未生成审计结论。</aside>")
    if pending:
        parts.append("<h2>一级科目待核</h2><p>编码参考与方向仅为建议。原名缺失时请查科目表，尤其注意企业自定义编码。</p>")
        parts.append(_table(("编码", "原名", "编码参考", "建议方向", "建议类别", "末级示例"), pending))
    if source.unmatched:
        parts.append("<h2>余额表未列示的分录</h2><p>按科目分别汇总，借方和贷方各自合计为零。"
                     "请逐条核对原凭证与冲销依据。确认排除后仅保留在差异清单中，不参与填列或抽样。</p>")
        parts.append(_table(("原行", "日期", "凭证", "科目", "名称", "借方", "贷方"),
                            ((i.line, i.date, i.voucher, i.code, source.names[i.code],
                              f"{i.debit:,.2f}", f"{i.credit:,.2f}") for i in source.unmatched)))
    mixed = []
    for code, items in sorted(source.auxiliary.items()):
        debit, credit = (sum(row[2][i] for row in items) for i in (8, 9))
        if debit and credit:
            mixed.append((code, source.accounts[code][0], len(items), f"{debit:,.2f}", f"{credit:,.2f}",
                          f"{debit-credit:,.2f}"))
    if mixed:
        parts.append(f"<h2>期末辅助明细借贷并存 · {len(mixed)} 个科目</h2>"
                     "<p>同一科目下不同辅助项同时有借方、贷方余额。请结合明细判断列报，未自动重分类。</p>")
        parts.append(_table(("科目", "名称", "明细数", "期末借方", "期末贷方", "借减贷"), mixed))
    parts.append("<footer>来源文件与 SHA-256")
    for name, _, _, digest in source.fingerprints:
        parts.append(f"<p>{escape(Path(name).name)} · {digest}</p>")
    parts.append("</footer></body></html>")
    if not valid_fingerprint(source.fingerprints, len(source.fingerprints)):
        raise ValueError("企业 Excel 来源已变化，请重新导入并复核。")
    with path.open("x", encoding="utf-8") as stream:
        stream.write("".join(parts))
    return path
