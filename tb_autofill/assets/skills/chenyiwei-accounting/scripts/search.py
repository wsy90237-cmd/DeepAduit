"""Search chenyiwei QA corpus by keywords.

Usage:
    python search.py 净额法 总额法 --limit 8
    python search.py 递延所得税 亏损 --year 2024 --limit 5

Each result prints year, title, matched snippet, and char offsets so the agent
can decide whether to read the full record from data/qa.jsonl.
"""
import argparse
import json
import os
import re
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CORPUS = os.path.join(BASE, "data", "qa.jsonl")


def load(year=None):
    with open(CORPUS, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if year and rec.get("year") != year:
                continue
            yield rec


def snippet(text, words, width=160):
    for w in words:
        i = text.find(w)
        if i >= 0:
            start = max(0, i - width // 2)
            return text[start:start + width].replace("\n", " ")
    return text[:width].replace("\n", " ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("words", nargs="+", help="keywords; ALL must appear")
    ap.add_argument("--year", default=None, help="filter by year, e.g. 2024")
    ap.add_argument("--limit", type=int, default=8)
    ap.add_argument("--full", action="store_true", help="print full body")
    args = ap.parse_args()

    hits = []
    for rec in load(args.year):
        body = rec.get("question", "") + rec.get("answer", "")
        if all(w in body or w in rec.get("title", "") for w in args.words):
            hits.append((len(body), rec))

    hits.sort(key=lambda x: -x[0])
    if not hits:
        print("no match")
        return 1

    print(f"matched {len(hits)} records, showing top {min(args.limit, len(hits))}\n")
    for n, rec in hits[: args.limit]:
        body = rec.get("question", "") + rec.get("answer", "")
        print(f"[{rec['year']}] {rec.get('title') or '(no title)'}  ({n} chars, no={rec.get('no')})")
        if args.full:
            print(body.replace("\n", " ")[:1200])
        else:
            print("  " + snippet(body, args.words))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
