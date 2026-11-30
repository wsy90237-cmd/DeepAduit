# 语料构建链（skill-corpus）

本目录保存两个离线 skill 的**语料来源与构建脚本**，用于复现、扩充与复核 `tb_autofill/assets/skills/` 下的知识资产。程序运行时只读 `assets/skills/`，不读本目录；本目录不参与打包。

| 子目录 | 对应 skill | 作用 |
|---|---|---|
| `chenyiwei-accounting/` | 陈版主会计判断 | 论坛原始文本 → 结构化问答库 → 主题蒸馏 |
| `ipo-financial-review/` | IPO 财务核查 | 招股书抓取文本 → 章节化摘要 |

---

## 一、陈版主会计判断

### 数据流

```
raw/*.txt                论坛导出原文（人工整理，UTF-8）
   │  parse.py           按「提问人」分块，启发式切分回答，康熙部首归一化为常用汉字
   ▼
data/qa.jsonl            结构化问答库（每行一条 JSON）
   │  sample.py          按 15 个主题分层抽样，跨年份配额，供人工蒸馏阅读
   ├──────────────────► sample/*.txt
   │  digest.py          按主题取「问题摘要 + 结论尾部」，写入蒸馏集
   └──────────────────► digest/*.txt
```

`qa.jsonl` 字段：`src`、`year`、`no`、`title`、`asker`、`question`、`answer`、`qlen`、`alen`、`split`。

### 运行

```bash
cd skill-corpus/chenyiwei-accounting

# 1. 原始文本 → 问答库，需先在当前目录准备 raw/ 与 data/qa.jsonl
python parse.py

# 2. 主题抽样（读取 ./qa.jsonl）
python sample.py

# 3. 主题蒸馏（读取 ./qa.jsonl）
python digest.py
```

三个脚本均以自身所在目录为基准（`BASE`），不依赖调用位置。

### 输入来源

- `raw/A_cpa_bbs_2024.txt`：2024 年版块整理稿，按标题分块。
- `raw/B_2024.txt`、`C_2023.txt`、`D_2022.txt`、`E_2020.txt`：按年度整理的问答稿，含「提问人／回答人」标记。
- `raw/F_2010_2019.txt`：2010—2019 年合集，**当前未纳入 `parse.py` 的 `FILES` 清单**，仅作原始素材留存。

### 已交付资产

运行时分发的 `assets/skills/chenyiwei-accounting/data/qa.jsonl.gz` 即本链第 1 步产物的 gzip 版本，2240 条。如需从零重建：

```bash
# 从已分发资产还原输入
gunzip -c ../../tb_autofill/assets/skills/chenyiwei-accounting/data/qa.jsonl.gz > qa.jsonl
python sample.py && python digest.py
```

`digest/` 收录 15 个主题的蒸馏集与两份批次文件，是 `references/*.md` 的写作素材，可独立阅读。

---

## 二、IPO 财务核查

### 数据流

```
抓取结果目录（--result-dir）
  mcp-ima-mcp-fetch_media_content-*.txt    招股书正文（JSON，content 字段为全文）
   │  grab.py            识别公司与板块，抽取章节标题 + 13 类财务披露关键词段落
   ▼
摘要目录（--out-dir，默认 corpus/prospectus/）
  <公司>_<板块>.md
   │  aggregate.py       统计板块构成、披露主题覆盖矩阵、各板块章节骨架
   ▼
控制台报告
```

### 运行

```bash
cd skill-corpus/ipo-financial-review

# 抽取摘要：抓取目录必须显式指定，源码不含本机路径
python grab.py --result-dir "D:/抓取结果/tool-results"

# 也可用环境变量
TB_RESULT_DIR="D:/抓取结果/tool-results" python grab.py

# 统计报告：直接指向仓库内已分发的摘要，避免重复存放
python aggregate.py --dir ../../tb_autofill/assets/skills/ipo-financial-review/data/digests
```

`grab.py` 参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--result-dir` | 环境变量 `TB_RESULT_DIR` | 抓取结果目录，必填 |
| `--out-dir` | `./prospectus` | 摘要输出目录 |
| `--min-chars` | `60000` | 正文最小字符数，低于此值视为非招股书片段 |

`--out-dir` 目录下的 `_processed.txt` 记录已处理文件名，重复运行只处理新增文件。

`aggregate.py` 参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--dir` | `./prospectus` | 摘要目录 |

### 板块识别规则

摘要首行为 `# 公司名（板块）`。板块从右向左取第一个属于 `主板／科创板／创业板／北交所／新三板／港股` 的括号内容——公司名本身可能含中文括号（如「加特兰微电子科技（上海）股份有限公司（科创板）」），取首个括号会误判。

除六个板块外，`aggregate.py` 会把无法归类的样本单列为「未识别板块」，不静默丢弃。

### 已交付资产

运行时分发的摘要位于 `assets/skills/ipo-financial-review/data/digests/`，共 18 份，板块构成为主板 2、科创板 4、创业板 4、北交所 2、新三板 2、港股 4。本目录不再重复存放同一批文件。

---

## 三、已知限制

1. **回答切分率**：2240 条中约 163 条成功切分出独立回答字段（`split=true`），其余以提问原文为主。检索命中后应回读全文，不应把摘要尾部当作陈版原话。
2. **年度覆盖**：入库年份为 2020、2022、2023、2024；2010—2019 与 2021 缺失。
3. **港股简繁**：港股摘要为繁体，简体关键词无法命中，`aggregate.py` 已内置繁体词表，自定义检索需同时覆盖简繁。
4. **摘要非原文**：摘要保留章节骨架与关键词段落，用于定位先例，个案判断须回查招股书原文。
5. **原始文本版权**：`raw/` 与摘要均来自公开发布内容，著作权归原作者与发行人，仅限内部研究使用，不得对外分发。
