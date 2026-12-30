"""显式输出约束：当用户明确要求“只给一个标题，且限字数”时，只交付一个标题。

多个备选或普通长文不受影响；规则按当轮问题解析，不改写历史。
"""

from __future__ import annotations

import re

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _number(token):
    token = str(token or "").strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    if token in _CN_DIGITS:
        return _CN_DIGITS[token]
    if "十" in token:
        left, _, right = token.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if (left and left not in _CN_DIGITS) or (right and right not in _CN_DIGITS):
            return None
        return tens * 10 + ones
    return None


_NAMING = re.compile(
    r"(?:起|取|想|拟)(?:个|一个|一下)?(?:名字|名称|标题|书名|片名|题目)|"
    r"(?:故事|文章|书|电影|项目|作品|小说|诗|画).{0,8}(?:起名|取名|命名|名字|标题)|命名")
_SINGLE = re.compile(
    r"只(?:给|要|说|写|需|用|能|可以|需要)?(?:给|出|写|说|来)?\s*(?:一|1)\s*(?:个|条|种|项)|"
    r"仅(?:给|要|说|写|需)?\s*(?:一|1)\s*(?:个|条|种)|"
    r"不(?:要|必|用|需要)(?:给|列|写|说)?(?:多个|几个|备选|候选)|"
    r"一个就(?:行|好|够|可以)|唯一(?:的)?(?:一个)?")
_MULTIPLE = re.compile(
    r"(?:给|要|说|写|列|提供|出|来)?\s*(?:两|二|三|四|五|六|七|八|九|十|几|多|\d+)\s*"
    r"(?:个|条|种)\s*(?:备选|候选|名字|标题)?|备选|候选|多给|多来|来几个|给几个")
_LENGTH = re.compile(
    r"(?:不超过|最多|至多|不超|控制在|限制在)?\s*([零〇一二两三四五六七八九十\d]{1,3})\s*"
    r"(?:个)?(?:汉字|字)\s*(?:以内|之内|以下|内)|"
    r"(?:不超过|最多|至多)\s*([零〇一二两三四五六七八九十\d]{1,3})\s*(?:个)?(?:汉字|字)")

_META = re.compile(
    r"备选|候选|可选|或者|也可以|还可以|解释|说明|含义|寓意|理由|因为|希望|抱歉|"
    r"注[:：]|废稿|版本|方案|不对|改成|重来|字数|字以内|共\s*\d+\s*字|自我纠错|最终")
_CUE = re.compile(r"(?:不对|说错|写错|改(?:成|为)|更正(?:为)?|重来|应该是|换个)[，,：:\s]*")
_LABEL = re.compile(
    r"^(?:最终)?(?:标题|名字|名称|书名|片名|题目|答案|结果|推荐(?:标题|名字)?)\s*[:：\-—]\s*")
_ENUM = re.compile(r"^\s*(?:\d+[\.、)）:：]|[一二三四五六七八九十]+[、.)）]|[-*•·])\s*")
_TRAILING = "。！？!?，,；;：:、 \t"


def for_question(question):
    """识别单标题限字约束；要求多个备选或普通描述时返回 None。"""
    text = str(question or "")
    if not text.strip() or not _NAMING.search(text):
        return None
    multiple = bool(_MULTIPLE.search(text))
    single = bool(_SINGLE.search(text))
    if multiple and not single:
        return None
    if not single:
        return None
    max_chars = None
    match = _LENGTH.search(text)
    if match:
        max_chars = _number(match.group(1) or match.group(2))
    if max_chars is not None and not 1 <= max_chars <= 50:
        return None
    return {"kind": "single_title", "max_chars": max_chars}


def _clean(candidate):
    value = str(candidate or "").strip()
    while True:
        updated = value.strip().strip("*#` \t")
        updated = _LABEL.sub("", updated)
        updated = _ENUM.sub("", updated)
        if updated == value:
            break
        value = updated
    value = re.sub(r"[（(][^（）()]{0,24}[）)]", "", value).strip()
    value = value.strip("《》「」『』“”\"'‘’`*# \t")
    value = value.strip(_TRAILING)
    return value.strip()


def _count(value):
    return len(re.sub(r"\s+", "", str(value or "")))


def _candidates(segment):
    text = str(segment or "").strip()
    if not text:
        return []
    found = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("```"):
            continue
        bracketed = re.findall(r"《([^》\n]{1,40})》|“([^”\n]{1,40})”", line)
        if bracketed:
            for first, second in bracketed:
                value = _clean(first or second)
                if value:
                    found.append(value)
            continue
        if _META.search(line):
            continue
        if re.search(r"[。！？!?]", line) and _count(line) > 12:
            continue
        value = _clean(line)
        if value:
            found.append(value)
    return found


def enforce(text, contract):
    """按约束裁剪成单行单标题；不截断明确要求的多备选或普通长文。"""
    raw = str(text or "").strip()
    if not raw or not contract:
        return raw
    max_chars = contract.get("max_chars")
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    joined = "\n".join(lines)
    candidates = []
    cues = list(_CUE.finditer(joined))
    if cues:
        tail = joined[cues[-1].end():].strip()
        candidates.extend(_candidates(tail))
    candidates.extend(_candidates(joined))
    deduped = []
    for item in candidates:
        if item and item not in deduped:
            deduped.append(item)

    chosen = ""
    for candidate in deduped:
        if _count(candidate) < 1:
            continue
        if max_chars is not None and _count(candidate) > max_chars:
            continue
        if re.search(r"[，。；;：:]", candidate):
            continue
        chosen = candidate
        break
    if not chosen:
        chosen = deduped[0] if deduped else _clean(lines[0] if lines else raw)
    if max_chars is not None and _count(chosen) > max_chars:
        chars = [char for char in chosen if not char.isspace()]
        trimmed = "".join(chars[:max_chars])
        while len(trimmed) > 1 and trimmed[-1] in "的了之着地得和与及、，。 ":
            trimmed = trimmed[:-1]
        chosen = trimmed
    chosen = re.sub(r"\s+", " ", chosen).strip()
    return chosen
