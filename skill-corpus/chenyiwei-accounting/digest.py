"""Build distillation digests: question digest + conclusion tail per topic."""
import json, os, re, collections

BASE = os.path.dirname(os.path.abspath(__file__))
rows = [json.loads(l) for l in open(os.path.join(BASE, "qa.jsonl"), encoding="utf-8")]

TOPICS = {
 "合并报表": ["合并报表","合并范围","合并抵销","抵消","少数股东","处置子公司","丧失控制权","同一控制","非同一控制","购买日","商誉"],
 "长期股权投资": ["长期股权投资","权益法","联营","合营","共同控制","丧失重大影响"],
 "收入确认": ["收入确认","总额法","净额法","履约义务","时段法","时点法","控制权转移","合同资产","合同负债","可变对价","主要责任人"],
 "金融工具": ["金融资产","金融负债","摊余成本","预期信用损失","终止确认","保理","ABS","资产证券化","应收款项融资","贴现"],
 "所得税": ["递延所得税","所得税","可抵扣","暂时性差异"],
 "租赁": ["使用权资产","租赁负债","售后回租","融资租赁","经营租赁"],
 "资产减值": ["减值","可收回金额","资产组","存货跌价","坏账准备"],
 "研发与无形资产": ["研发支出","资本化","开发支出","无形资产","专利"],
 "固定资产与在建": ["固定资产","在建工程","折旧","借款费用","试运行"],
 "股份支付": ["股份支付","股权激励","限制性股票","等待期"],
 "政府补助": ["政府补助","专项应付款","财政补贴","财政拨款","递延收益"],
 "现金流量表": ["现金流量","经营活动","筹资活动","投资活动","现金等价物"],
 "审计与验资": ["审计程序","验资","审计报告","期初余额","控制测试","函证"],
 "IPO与监管": ["IPO","业绩承诺","对赌","问询","退市"],
 "PPP_BOT": ["PPP","BOT","特许经营","可用性付费","社会资本"],
}

def tags(r):
    t = r["title"] + r["question"] + r["answer"]
    return [k for k, ws in TOPICS.items() if any(w in t for w in ws)]

def digest(r):
    body = r["question"] + ("\n" + r["answer"] if r["answer"] else "")
    body = re.sub(r'\s+', ' ', body).strip()
    if r["src"] == "A_cpa_bbs_2024":
        # 解答： marker gives a clean cut
        m = re.search(r'解答[：:]', body)
        if m and len(body) - m.end() > 120:
            q, a = body[:m.start()], body[m.end():]
        else:
            cut = int(len(body) * 0.55)
            q, a = body[:cut], body[cut:]
    else:
        cut = int(len(body) * 0.55)
        q, a = body[:cut], body[cut:]
    q = q.strip()[:130]
    a = a.strip()
    a = a[-520:] if len(a) > 520 else a     # conclusion lives at the tail
    return q, a

def score(r):
    n = r["qlen"] + r["alen"]
    return -abs(n - 900)

groups = collections.defaultdict(list)
for r in rows:
    if r["qlen"] < 300:
        continue
    for t in tags(r):
        groups[t].append(r)

PLAN = {"合并报表": 18, "长期股权投资": 14, "收入确认": 16, "金融工具": 16,
        "所得税": 10, "租赁": 9, "资产减值": 7, "研发与无形资产": 8,
        "固定资产与在建": 9, "股份支付": 7, "政府补助": 6, "现金流量表": 7,
        "审计与验资": 7, "IPO与监管": 7, "PPP_BOT": 6}

os.makedirs(os.path.join(BASE, "digest"), exist_ok=True)
seen = set()
total = 0
manifest = []
for topic, k in PLAN.items():
    items = sorted(groups[topic], key=score, reverse=True)
    picked, yr = [], collections.Counter()
    for r in items:
        key = (r["src"], r["no"], r["question"][:40])
        if key in seen:
            continue
        if yr[r["year"]] >= max(2, k // 3):
            continue
        picked.append(r); seen.add(key); yr[r["year"]] += 1
        if len(picked) >= k:
            break
    lines = [f"########## {topic}（{len(picked)} 条） ##########"]
    for i, r in enumerate(picked, 1):
        q, a = digest(r)
        lines.append(f"[{topic}-{i}|{r['year']}] 问：{q}\n→ 陈版结论：{a}\n")
    txt = "\n".join(lines)
    with open(os.path.join(BASE, "digest", topic + ".txt"), "w", encoding="utf-8") as fh:
        fh.write(txt)
    total += len(txt); manifest.append((topic, len(picked), len(txt)))

for t, n, c in manifest:
    print(f"{t:12s} {n:3d} 条  {c:6d} 字")
print("TOTAL chars", total)
