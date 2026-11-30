"""Sample high-signal items per topic for distillation reading."""
import json, os, collections

BASE = os.path.dirname(os.path.abspath(__file__))
rows = [json.loads(l) for l in open(os.path.join(BASE, "qa.jsonl"), encoding="utf-8")]

TOPICS = {
 "合并报表": ["合并报表","合并范围","合并抵销","抵消","少数股东","处置子公司","丧失控制权","同一控制","非同一控制","购买日","商誉"],
 "长期股权投资": ["长期股权投资","权益法","联营","合营","共同控制","增资","减资","丧失重大影响"],
 "收入确认": ["收入确认","总额法","净额法","履约义务","时段法","时点法","控制权转移","合同资产","合同负债","可变对价","主要责任人"],
 "金融工具": ["金融资产","金融负债","摊余成本","预期信用损失","终止确认","保理","ABS","资产证券化","应收款项融资","贴现","公允值"],
 "所得税": ["递延所得税","所得税","可抵扣","暂时性差异","税会差异"],
 "租赁": ["使用权资产","租赁负债","售后回租","融资租赁","经营租赁","租赁"],
 "资产减值": ["减值","可收回金额","资产组","存货跌价","坏账准备"],
 "研发与无形资产": ["研发支出","资本化","开发支出","无形资产","专利"],
 "固定资产与在建": ["固定资产","在建工程","折旧","借款费用","试运行"],
 "股份支付": ["股份支付","股权激励","限制性股票","行权","等待期"],
 "政府补助": ["政府补助","专项应付款","财政补贴","财政拨款","递延收益"],
 "现金流量表": ["现金流量","经营活动","筹资活动","投资活动","现金等价物"],
 "审计与验资": ["审计程序","验资","审计报告","期初余额","内控","函证","审计准则"],
 "IPO与监管": ["IPO","业绩承诺","对赌","问询","退市","监管"],
 "PPP_BOT": ["PPP","BOT","特许经营","可用性付费","社会资本"],
}

def tags(r):
    t = r["title"] + r["question"] + r["answer"]
    return [k for k, ws in TOPICS.items() if any(w in t for w in ws)]

def score(r):
    n = r["qlen"] + r["alen"]
    # prefer substantial but not bloated items
    if n > 1400: n = 1400 - (n - 1400) // 4
    return n

groups = collections.defaultdict(list)
for r in rows:
    for t in tags(r):
        groups[t].append(r)

PLAN = {  # topic -> how many samples
 "合并报表": 22, "长期股权投资": 18, "收入确认": 20, "金融工具": 20,
 "所得税": 12, "租赁": 10, "资产减值": 8, "研发与无形资产": 8,
 "固定资产与在建": 10, "股份支付": 8, "政府补助": 6, "现金流量表": 8,
 "审计与验资": 8, "IPO与监管": 8, "PPP_BOT": 6,
}

os.makedirs(os.path.join(BASE, "sample"), exist_ok=True)
seen = set()
for topic, k in PLAN.items():
    items = sorted(groups[topic], key=score, reverse=True)
    picked, yr = [], collections.Counter()
    for r in items:
        key = (r["src"], r["no"])
        if key in seen:
            continue
        if yr[r["year"]] >= max(2, k // 3):   # spread across years
            continue
        picked.append(r); seen.add(key); yr[r["year"]] += 1
        if len(picked) >= k:
            break
    lines = [f"########## 主题：{topic}（共 {len(picked)} 条样本） ##########\n"]
    for i, r in enumerate(picked, 1):
        body = (r["question"] + ("\n[答]\n" + r["answer"] if r["answer"] else ""))
        body = body[:900].replace("\n", " ")
        lines.append(f"【{topic}-{i} | {r['year']} | {r['title'] or '(无标题)'}】\n{body}\n")
    fn = os.path.join(BASE, "sample", f"{topic}.txt")
    with open(fn, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    print(f"{topic:12s} picked={len(picked):3d} chars={sum(len(x) for x in lines):7d}")
print("total chars", sum(os.path.getsize(os.path.join(BASE,'sample',f)) for f in os.listdir(os.path.join(BASE,'sample'))))
