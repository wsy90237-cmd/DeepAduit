"""Extract structured digests from fetched prospectus PDFs.

Scans the tool-results directory for fetched ima media payloads that have not
been processed yet, then writes a section-aware digest per prospectus into
corpus/prospectus/. Designed for IPO financial due-diligence distillation:
we keep headings, risk-factor titles, and the passages around financial
disclosure keywords rather than the whole document.
"""
import argparse
import glob
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUT_DIR = os.path.join(BASE, "prospectus")
# 抓取结果目录：优先命令行 --result-dir，其次环境变量 TB_RESULT_DIR。
# 不在源码中写死本机路径，避免换机运行失败与目录结构外泄。
DEFAULT_RESULT_DIR = os.environ.get("TB_RESULT_DIR", "")

# sections we care about for financial verification work
TOPICS = {
    "收入确认": ["收入确认", "履约义务", "控制权转移", "时段法", "时点法", "总额法", "净额法"],
    "客户集中": ["客户集中", "前五大客户", "第一大客户", "客户依赖"],
    "供应商集中": ["供应商集中", "前五大供应商", "关联采购"],
    "应收账款": ["应收账款周转率", "应收账款余额", "账龄", "坏账准备", "信用政策"],
    "毛利率": ["毛利率", "毛利变动", "单位成本", "销售单价"],
    "存货": ["存货周转率", "跌价准备", "存货余额"],
    "期间费用": ["销售费用率", "管理费用率", "研发费用率", "股份支付"],
    "现金流": ["经营活动产生的现金流量净额", "现金流为负", "收现比"],
    "关联交易": ["关联交易", "关联方资金", "同业竞争"],
    "收入核查": ["函证", "走访", "穿行测试", "细节测试", "截止性测试", "IT 系统"],
    "内控": ["内部控制", "内控缺陷", "资金占用", "转贷", "票据融资"],
    "募投": ["募集资金", "募投项目", "产能利用率", "新增产能"],
    "持续经营": ["持续经营能力", "累计未弥补亏损", "对赌", "回购条款"],
}


HK_TOPICS = {
    "收入確認": ["收入確認", "履約義務", "控制權轉移", "總額法", "淨額法"],
    "客戶集中": ["客戶集中", "最大客戶", "五大客戶"],
    "供應商集中": ["供應商集中", "五大供應商", "關連採購"],
    "應收賬款": ["應收賬款", "賬齡", "預期信貸虧損"],
    "毛利率": ["毛利率", "毛利及毛利率", "單位成本"],
    "存貨": ["存貨", "存貨撥備", "存貨周轉"],
    "期間費用": ["銷售開支", "行政開支", "研發開支", "以股份為基礎的付款"],
    "現金流": ["經營活動所得現金", "經營活動現金流"],
    "關聯交易": ["關連交易", "關聯交易", "同業競爭"],
    "收入核查": ["函證", "實地視察", "穿行測試", "截止性測試"],
    "內控": ["內部控制", "資金佔用", "內控缺陷"],
    "募投": ["所得款項用途", "集資所得", "產能"],
    "持續經營": ["持續經營", "累計虧損", "對賭", "回購權"],
}


def board_of(text):
    head = text[:8000]
    if "聯交所" in head or "申请版本" in head or "申請版本" in head or "招股章程" in head:
        return "港股"
    if "科创板" in head:
        return "科创板"
    if "创业板" in head:
        return "创业板"
    if "北京证券交易所" in head:
        return "北交所"
    if "全国股转" in head or "公开转让说明书" in head:
        return "新三板"
    if "主板" in head:
        return "主板"
    return "未知"


def company_of(text):
    BAD = ("交易所", "监察委员会", "監察委員會", "證券及期貨", "证券及期货", "聯交所", "证监会", "證監會")
    pats = (r'#\s+([\u4e00-\u9fa5（）()]{4,30}?(?:股份有限公司|有限公司))',
            r'([\u4e00-\u9fa5（）()]{4,30}?(?:股份有限公司|有限公司))')
    for pat in pats:
        for m in re.finditer(pat, text[:8000]):
            name = m.group(1)
            if not any(b in name for b in BAD):
                return name
    return "未知公司"


def clean(s):
    s = s.replace("\u00a0", " ")
    s = re.sub(r'!\[\]\([^)]*\)', '', s)          # images
    s = re.sub(r'\|\s*', ' ', s)                   # table pipes
    s = re.sub(r'[ \t]+', ' ', s)
    s = re.sub(r'\n{2,}', '\n', s)
    return s.strip()


def headings(text):
    hs = re.findall(r'^#{1,3}\s*(.{2,50})$', text, re.M)
    keep = []
    for h in hs:
        h = h.strip()
        if re.match(r'^(第[一二三四五六七八九十]+节|一|二|三|四|五|六|七|八|九|十|\(|（)', h) or len(h) < 30:
            keep.append(h)
    return keep


def passages(text, kws, limit=1, width=520):
    out = []
    for kw in kws:
        for m in re.finditer(re.escape(kw), text):
            seg = text[max(0, m.start() - 80): m.start() + width]
            seg = clean(seg)
            if len(seg) > 120 and not any(seg[:60] in o for o in out):
                out.append(seg)
            if len(out) >= limit:
                break
        if len(out) >= limit:
            break
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="把已抓取的招股书文本抽取为章节化摘要，写入 corpus/prospectus/。")
    ap.add_argument("--result-dir", default=DEFAULT_RESULT_DIR,
                    help="抓取结果目录，内含 mcp-ima-mcp-fetch_media_content-*.txt；"
                         "也可用环境变量 TB_RESULT_DIR 指定")
    ap.add_argument("--min-chars", type=int, default=60000,
                    help="正文最小字符数，低于此值视为非招股书片段（默认 60000）")
    ap.add_argument("--out-dir", default=DEFAULT_OUT_DIR,
                    help="摘要输出目录，默认 corpus/prospectus/")
    args = ap.parse_args(argv)
    if not args.result_dir or not os.path.isdir(args.result_dir):
        print("未找到抓取结果目录：请用 --result-dir 或环境变量 TB_RESULT_DIR 指定",
              file=sys.stderr)
        return 2

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    seen_path = os.path.join(out_dir, "_processed.txt")

    seen = set()
    if os.path.exists(seen_path):
        seen = set(open(seen_path, encoding="utf-8").read().split())
    files = sorted(glob.glob(os.path.join(args.result_dir, "mcp-ima-mcp-fetch_media_content-*.txt")),
                   key=os.path.getmtime)
    new = [f for f in files if os.path.basename(f) not in seen]
    if not new:
        print("no new payloads")
        return 0

    with open(seen_path, "a", encoding="utf-8") as sf:
        for f in new:
            try:
                d = json.load(open(f, encoding="utf-8"))
                t = d["content"] if isinstance(d, dict) else ""
            except Exception as e:
                print("skip", os.path.basename(f), e)
                continue
            if len(t) < args.min_chars:
                continue
            if not any(k in t[:20000] for k in ("招股说明书", "公开转让说明书", "申请版本",
                                                "招股章程", "申請版本", "公開轉讓說明書",
                                                "香港聯合交易所", "香港联合交易所")):
                continue          # not a prospectus payload
            comp = company_of(t)
            board = board_of(t)
            t2 = clean(t)
            hs = headings(t)
            topics = HK_TOPICS if board == "港股" else TOPICS
            lines = [f"# {comp}（{board}）", f"原文 {len(t)} 字符，标题 {len(hs)} 个", "", "## 章节目录"]
            lines += ["- " + h for h in hs[:70]]
            for topic, kws in topics.items():
                ps = passages(t2, kws)
                if ps:
                    lines.append(f"\n## {topic}")
                    for p in ps:
                        lines.append("- " + p.replace("\n", " ")[:520])
            name = re.sub(r'[\\/:*?"<>|\s]', "", comp)[:22] + "_" + board
            out = os.path.join(out_dir, name + ".md")
            k = 1
            while os.path.exists(out):
                out = os.path.join(out_dir, f"{name}_{k}.md")
                k += 1
            open(out, "w", encoding="utf-8").write("\n".join(lines))
            sf.write(os.path.basename(f) + "\n")
            print(f"OK {comp} [{board}] raw={len(t)} digest={sum(len(x) for x in lines)} -> {os.path.basename(out)}")


if __name__ == "__main__":
    sys.exit(main())
