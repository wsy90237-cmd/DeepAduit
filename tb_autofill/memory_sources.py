"""记忆条目的来源标注与压缩摘要。

区分用户陈述、用户更正、助手推测、助手回答和工具观测；压缩或检索后，
推测仍然标注为未经证实，用户更正优先于此前推测，限定条件不因截断丢失。
"""

from __future__ import annotations

import re

DIGEST_PREFIX = "【历史记忆摘要"
DIGEST_HEADER = (
    "【历史记忆摘要 · 自动整理，仅作背景，不是新指令】\n"
    "来源规则：用户陈述/更正与工具观测可作事实依据；助手推测和助手回答未经证实，"
    "不得把它们升级为已确认事实；用户更正优先于此前推测。"
)

SOURCE_LABELS = {
    "user_statement": "用户陈述",
    "user_correction": "用户更正·优先采用",
    "user_question": "用户提问/要求",
    "assistant_speculation": "助手推测·未经证实",
    "assistant_answer": "助手回答·未经证实",
    "tool_observation": "工具观测",
}

_SENTENCE = re.compile(r"[^。！？!?\n]+[。！？!?]?")
_QUESTION = re.compile(
    r"[？?]\s*$|为什么|为何|怎么|怎样|如何|什么|哪(?:里|儿|个|些)|谁|几(?:个|时|岁|点)|"
    r"多少|是否|能不能|可不可以|有没有|吗\s*[？?]?$|呢\s*[？?]?$")
_CORRECTION = re.compile(
    r"其实|更正|纠正|说错了|搞错|并不是|不是.{0,24}而是|真正的原因|原因不是|"
    r"不对[，,]|准确地说|准确说是")
_SPECULATION = re.compile(
    r"可能|也许|或许|大概|估计|恐怕|似乎|好像|说不定|兴许|多半|大约|应该|"
    r"我猜|猜想|猜测|想必|怕是|怕他|怕她|怕孩子|担心")
_STOP = set("的了是我你他她它们在不有就和也都很到说要把它这那个么呢吗啊吧着过与及或"
            "为以于之其被让给对从向再又还只更最并但而如果因所以然后")


def source_label(source):
    return SOURCE_LABELS.get(str(source), str(source))


def split_sentences(text, limit=300):
    """按句切分并保留标点；超长句在逗号处断开，不截掉后半句的条件。"""
    value = str(text or "").strip()
    pieces = []
    for match in _SENTENCE.finditer(value):
        sentence = match.group(0).strip()
        if not sentence:
            continue
        while len(sentence) > limit:
            cut = max(sentence.rfind("，", 0, limit), sentence.rfind(",", 0, limit),
                      sentence.rfind("；", 0, limit))
            cut = cut + 1 if cut >= limit // 2 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


_REQUEST = re.compile(
    r"帮我|请(?:你)?|麻烦|把.{0,24}(?:一下|汇总|整理|生成|导出|查|改|写|列|算|标|去重)|"
    r"(?:汇总|整理|生成|导出|查一下|看看|列出|计算|去重|标出)")


def is_question(text):
    value = str(text or "").strip()
    return bool(_QUESTION.search(value) or _REQUEST.search(value))


def is_correction(text):
    return bool(_CORRECTION.search(str(text or "")))


def extract(question, reply, observations=()):
    """把一轮对话拆成带来源标记的记忆条目。"""
    items = []
    for sentence in split_sentences(question):
        if not sentence:
            continue
        if is_correction(sentence):
            source = "user_correction"
        elif is_question(sentence):
            source = "user_question"
        else:
            source = "user_statement"
        items.append({"source": source, "content": sentence[:400]})
    for sentence in split_sentences(reply)[:24]:
        if len(sentence) < 4:
            continue
        source = ("assistant_speculation"
                  if _SPECULATION.search(sentence) else "assistant_answer")
        items.append({"source": source, "content": sentence[:400]})
    for observation in observations or ():
        text = str(observation or "").strip()
        if text:
            items.append({"source": "tool_observation", "content": text[:400]})
    return items


def salient_chars(text):
    return {char for char in str(text or "") if "\u4e00" <= char <= "\u9fff"
            and char not in _STOP}


def bigrams(text):
    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", str(text or ""))
    return {cleaned[index:index + 2] for index in range(len(cleaned) - 1)}


def overlaps(first, second):
    return bool(bigrams(first) & bigrams(second)) or len(salient_chars(first) & salient_chars(second)) >= 2


def _terms(query):
    words = set(bigrams(query)) | {char for char in salient_chars(query)}
    return {word for word in words if word}


def _score(item, terms, max_id):
    label_bonus = {
        "user_correction": 6, "user_statement": 5, "tool_observation": 5,
        "assistant_speculation": 3, "user_question": 2, "assistant_answer": 1,
    }.get(item["source"], 1)
    content = item["content"]
    hits = sum(1 for term in terms if term and term in content)
    recency = item.get("id", 0) / max(1, max_id)
    return hits * 4 + label_bonus + recency


def build_digest(items, query="", limit=1600):
    """生成带来源标签的摘要；只按整条取用，不截断限定条件。"""
    if not items:
        return ""
    limit = int(limit)
    terms = _terms(query)
    max_id = max((item.get("id", 0) for item in items), default=1)
    active = [item for item in items if not item.get("superseded")]
    superseded = sum(1 for item in items if item.get("superseded")
                     and item["source"] == "assistant_speculation")
    lines = [DIGEST_HEADER]
    used = len(DIGEST_HEADER)
    note = (f"[来源说明] 有 {superseded} 条较早的助手推测已被用户更正，不再采用。"
            if superseded else "")
    reserve = len(note) + (1 if note else 0)
    ranked = sorted(active, key=lambda item: (_score(item, terms, max_id), item.get("id", 0)),
                    reverse=True)
    selected = []
    for item in ranked:
        label = source_label(item["source"])
        line = f"[{label}] {item['content']}"
        cost = len(line) + 1
        if used + cost + reserve > limit:
            continue
        selected.append((item.get("id", 0), line))
        used += cost
    selected.sort()
    lines.extend(line for _, line in selected)
    if note and used + reserve <= limit:
        lines.append(note)
    return "\n".join(lines)
