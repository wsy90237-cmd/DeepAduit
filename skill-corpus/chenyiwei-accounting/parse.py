"""Parse chenyiwei QA corpus (from ima PDFs) into structured JSONL.

PDF text extracted by the knowledge base loses the 回答人 marker on most items,
so we chunk by 提问人 and keep title / asker / time / raw body, then try to split
the answer with light heuristics. Reading is done downstream by the model.
"""
import re, json, os, unicodedata

BASE = os.path.dirname(os.path.abspath(__file__))

def fix(t):
    # only normalise Kangxi radicals (⼈ ⾦ ⽤ ...) into normal CJK, keep full-width punctuation
    out = []
    for c in t:
        o = ord(c)
        out.append(unicodedata.normalize("NFKC", c) if 0x2F00 <= o <= 0x2FDF else c)
    return "".join(out)

def clean(s):
    s = re.sub(r'[ \t]+', ' ', s)
    s = re.sub(r'\n{2,}', '\n', s)
    s = s.strip()
    return s

FILES = {
    "A_cpa_bbs_2024": ("2024-bbs", "block"),
    "B_2024": ("2024", "ask"),
    "C_2023": ("2023", "ask"),
    "D_2022": ("2022", "ask"),
    "E_2020": ("2020", "ask"),
}

ANS_OPEN = re.compile(r'^[^\n]{0,4}(?:回答人[：:]\s*chenyiwei|chenyiwei\s*回复|陈版主?回复)', re.M)

def parse_ask(path, src, year):
    t = fix(open(path, encoding="utf-8").read())
    t = re.sub(r'回答人[：:]\s*chenyiwei', '\n@@ANS@@\n', t)
    parts = re.split(r'提问人[：:]', t)
    out = []
    titles = [(m.start(), m.group(1), m.group(2).strip())
              for m in re.finditer(r'^#\s*(\d+)\s*[、．\.]\s*(.*)$', t, re.M)]
    for p in parts[1:]:
        body_full = p
        # title nearest before this chunk (in original text order is unreliable; use first # line inside)
        mt = re.search(r'^#\s*(\d+)\s*[、．\.]\s*(.*)$', p, re.M)
        title, no = (mt.group(2).strip(), mt.group(1)) if mt else ("", "")
        body = re.sub(r'^#\s*\d+\s*[、．\.].*$', '', p, flags=re.M)
        asker = body.split('\n', 1)[0][:60]
        if '@@ANS@@' in body:
            q, a = body.split('@@ANS@@', 1)
            q, a = clean(q), clean(a)
        else:
            q, a = clean(body), ""
        if len(q) + len(a) < 60:
            continue
        out.append(dict(src=src, year=year, no=no, title=title, asker=clean(asker),
                        question=q, answer=a, qlen=len(q), alen=len(a),
                        split=bool(a)))
    return out

def parse_block(path, src, year):
    t = fix(open(path, encoding="utf-8").read())
    ms = list(re.finditer(r'^#\s*(\d+)\s*[、．\.]\s*(.*)$', t, re.M))
    out = []
    for i, m in enumerate(ms):
        end = ms[i + 1].start() if i + 1 < len(ms) else len(t)
        body = clean(t[m.end():end])
        if len(body) < 80:
            continue
        out.append(dict(src=src, year=year, no=m.group(1), title=m.group(2).strip(),
                        asker="", question=body, answer="", qlen=len(body),
                        alen=0, split=False))
    return out

rows = []
for k, (y, mode) in FILES.items():
    p = os.path.join(BASE, "raw", k + ".txt")
    if not os.path.exists(p):
        continue
    r = (parse_ask if mode == "ask" else parse_block)(p, k, y)
    rows += r
    print(f"{k:16s} {mode:6s} items={len(r):5d}  split={sum(1 for x in r if x['split']):4d}  chars={sum(x['qlen']+x['alen'] for x in r):8d}")

with open(os.path.join(BASE, "qa.jsonl"), "w", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")

print(f"\nTOTAL items={len(rows)} chars={sum(x['qlen']+x['alen'] for x in rows)}")
sizes = sorted(x['qlen'] + x['alen'] for x in rows)
print("item size p10=%d p50=%d p75=%d p90=%d max=%d" % (
    sizes[len(sizes)//10], sizes[len(sizes)//2], sizes[len(sizes)*3//4],
    sizes[len(sizes)*9//10], sizes[-1]))
