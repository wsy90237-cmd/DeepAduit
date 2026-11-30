"""Aggregate the prospectus digests: section skeleton by board, disclosure coverage.

Usage:
    python aggregate.py
    python aggregate.py --dir ../../tb_autofill/assets/skills/ipo-financial-review/data/digests

默认读取本目录下的 prospectus/；也可用 --dir 指向项目中已分发的 digests 目录，
避免同一批摘要在仓库里存两份。
"""
import argparse
import collections
import glob
import os
import re
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DIR = os.path.join(BASE, "prospectus")

BOARD_ORDER = ["主板", "科创板", "创业板", "北交所", "新三板", "港股"]
BOARD_SET = set(BOARD_ORDER)

# 简繁两套关键词都要统计：港股摘要为繁体，简表命中不了。
TOPIC_PROBES = [
    "收入确认", "客户集中", "供应商集中", "应收账款", "毛利率", "存货",
    "期间费用", "现金流", "关联交易", "收入核查", "内控", "募投", "持续经营",
    "收入確認", "客戶集中", "應收賬款", "關聯交易", "收入核查", "內控", "募投", "持續經營",
]


def board_of_heading(line):
    """从摘要首行 `# 公司名（板块）` 取板块。

    公司名本身可能含中文括号（如「加特兰微电子科技（上海）股份有限公司（科创板）」），
    因此不能取第一个括号，须从右往左找第一个属于已知板块的括号内容。
    """
    for name in reversed(re.findall(r'（([^（）]+)）', line)):
        if name in BOARD_SET:
            return name
    return "未知"


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="统计招股书摘要的板块构成、披露主题覆盖与章节骨架。")
    ap.add_argument("--dir", default=DEFAULT_DIR,
                    help="摘要目录，默认 corpus/prospectus/")
    args = ap.parse_args(argv)

    files = sorted(glob.glob(os.path.join(args.dir, "*.md")))
    if not files:
        print(f"未找到摘要文件：{args.dir}", file=sys.stderr)
        return 2

    by_board = collections.defaultdict(list)
    topics = collections.defaultdict(lambda: collections.Counter())
    sec_head = collections.defaultdict(collections.Counter)

    for f in files:
        t = open(f, encoding="utf-8").read()
        board = board_of_heading(t.split("\n")[0])
        by_board[board].append(os.path.basename(f))
        for sec in re.findall(r'^## (.+)$', t, re.M):
            if sec != "章节目录":
                topics[sec][board] += 1
        # main sections (第X节)
        for h in re.findall(r'^## 章节目录\n((?:- .+\n?)+)', t, re.M):
            for line in h.strip().split("\n"):
                s = line.lstrip("- ").strip()
                mm = re.match(r'^(第[一二三四五六七八九十]+节)\s*(.{0,12})', s)
                if mm:
                    sec_head[board][mm.group(1) + " " + mm.group(2)] += 1

    print(f"### 样本构成（共 {len(files)} 份）")
    for b in BOARD_ORDER:
        if b in by_board:
            print(f"  {b}: {len(by_board[b])} 份")
    unknown = [n for b, names in by_board.items() if b not in BOARD_SET for n in names]
    if unknown:
        print(f"  [未识别板块] {len(unknown)} 份：{', '.join(unknown)}")

    print("\n### 披露主题覆盖（命中份数 / 该板块份数）")
    for tp in TOPIC_PROBES:
        if tp not in topics:
            continue
        row = [f"{b} {topics[tp][b]}/{len(by_board[b])}"
               for b in BOARD_ORDER if b in by_board]
        print(f"  {tp:8s} " + " | ".join(row))

    print("\n### 各板块主要章节（出现次数）")
    for b in BOARD_ORDER:
        if b not in sec_head:
            continue
        print(f"\n[{b}]")
        for s, c in sec_head[b].most_common(12):
            print(f"  {c}× {s}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
