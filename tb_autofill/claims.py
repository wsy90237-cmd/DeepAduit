"""动作回执与完成声明核对。

工具没有成功回执时，最终文本不得把写入、核验或发送说成已经完成。
运行记录里的每项完成声明都来自对应成功结果；流式输出同样经过同一套改写。
"""

from __future__ import annotations

import re

CATEGORY_LABELS = {"send": "发送", "write": "写入", "verify": "核验"}

_SEND_VERBS = ("发给", "发送给", "发送到", "发送", "发出", "发到", "发过去",
               "转给", "转发给", "转发", "抄送给", "抄送", "通知给", "通知", "提交给",
               "提交", "上传", "报送", "报给", "寄出", "传给")
_WRITE_VERBS = ("写入", "写到", "写进", "保存到", "保存为", "保存", "存入", "生成",
                "导出", "创建", "新建", "修改", "更新", "删除", "归档", "记录",
                "注明", "标注", "填入", "填进", "填好", "填上")
_VERIFY_VERBS = ("核验", "核对", "检查", "验证", "校验", "复核", "测试", "扫描")

_VERB_ROOTS = {verb: verb for verb in (*_SEND_VERBS, *_WRITE_VERBS, *_VERIFY_VERBS)}
for _verb, _root in {
        "发给": "发", "发送给": "发送", "发送到": "发送", "发出": "发送", "发到": "发送",
        "发过去": "发送", "转给": "转发", "转发给": "转发", "抄送给": "抄送",
        "通知给": "通知", "提交给": "提交", "报给": "报送", "写到": "写入", "写进": "写入",
        "保存到": "保存", "保存为": "保存", "存入": "保存", "新建": "创建",
        "标注": "注明", "填入": "填", "填进": "填", "填好": "填", "填上": "填",
}.items():
    _VERB_ROOTS[_verb] = _root

# 否定、假设和疑问语境不能当作完成声明改写。
_GUARD = (r"(?<!未)(?<!没)(?<!有)(?<!尚)(?<!还)(?<!无)(?<!不)(?<!待)(?<!否)"
          r"(?<!若)(?<!果)(?<!假)(?<!设)")


def _alternation(words):
    return "|".join(sorted((re.escape(word) for word in words), key=len, reverse=True))


_SEND = re.compile(
    _GUARD + r"(?:已经|已)(?:为你|帮你|替你)?(?:把[^，。；\n：:]{0,14}?)?"
    r"(?P<verb>" + _alternation(_SEND_VERBS) + r")(?:了)?"
    r"(?P<target>[^，。；\n：:，]{0,14})(?:了|过去|出去)?")
_WRITE_PLACE = re.compile(
    _GUARD + r"(?:已经|已)在(?P<loc>[^，。；\n]{0,10}?)(?P<verb>"
    + _alternation(_WRITE_VERBS) + r")(?:了|好了)?")
_WRITE = re.compile(
    _GUARD + r"(?:已经|已)(?:为你|帮你|替你)?(?:把(?P<obj>[^，。；\n：:]{0,14}?))?(?P<verb>"
    + _alternation(_WRITE_VERBS) + r")(?:了|好|完成|成功|完毕)?")
_WRITE_BA = re.compile(
    _GUARD + r"把(?P<obj>[^，。；\n：:]{0,14}?)(?P<verb>"
    + _alternation(_WRITE_VERBS) + r")(?:了|好|完成|成功|完毕)")
_SEND_BA = re.compile(
    _GUARD + r"把(?P<obj>[^，。；\n：:]{0,14}?)(?P<verb>" + _alternation(_SEND_VERBS)
    + r")(?:了|过去|出去)(?P<target>[^，。；\n：:，]{0,10})")
_VERIFY = re.compile(
    _GUARD + r"(?:已经|已)(?P<verb>" + _alternation(_VERIFY_VERBS)
    + r")(?:过|了|完成|成功|完毕)?")

_PATTERNS = (
    ("send", _SEND),
    ("send", _SEND_BA),
    ("write", _WRITE_PLACE),
    ("write", _WRITE),
    ("write", _WRITE_BA),
    ("verify", _VERIFY),
)

_TAIL_SUFFIX = re.compile(r"(?:了|过去|出去|成功|完成|完毕)+$")


def capabilities(tool, declared=()):
    """工具影响类别：显式声明优先，否则按工具名推断。"""
    declared = tuple(str(item) for item in (declared or ()) if str(item) in CATEGORY_LABELS)
    if declared:
        return declared
    name = str(tool or "").casefold()
    found = []
    if re.search(r"send|mail|notify|message|publish|post|发给|发送", name):
        found.append("send")
    if re.search(r"export|write|save|create|generate|edit|update|delete|copy|"
                 r"organize|rename|append|写入|生成|导出", name):
        found.append("write")
    if re.search(r"verify|check|validate|review|scan|inspect|read|audit|test|"
                 r"核验|核对|检查|扫描", name):
        found.append("verify")
    return tuple(found)


def receipt(tool, ok, summary="", declared=()):
    return {"tool": str(tool), "ok": bool(ok), "summary": str(summary)[:300],
            "capabilities": capabilities(tool, declared)}


def _mentions(text, verb):
    root = _VERB_ROOTS.get(verb, verb)
    return bool(verb and (verb in text or root in text))


_TOOL_WORDS = (
    (r"export|导出", ("导出", "写入", "生成")),
    (r"write|save|写入|保存", ("写入", "保存")),
    (r"generate|create|生成|创建", ("生成", "创建")),
    (r"edit|update|modify|修改|更新", ("修改", "更新")),
    (r"delete|remove|删除", ("删除",)),
    (r"copy|organize|复制|整理", ("复制",)),
    (r"annotate|mark|注明|标注", ("注明",)),
    (r"verify|check|validate|review|核验|核对|检查", ("核验", "核对", "检查")),
    (r"send|mail|notify|发给|发送", ("发送", "发给")),
)


def _tool_words(tool):
    name = str(tool or "").casefold()
    words = []
    for pattern, labels in _TOOL_WORDS:
        if re.search(pattern, name):
            words.extend(labels)
    return " ".join(dict.fromkeys(words))


class _Evidence:
    """按类别和具体动作核对回执，避免“生成成功”替“写入失败”背书。"""

    def __init__(self, receipts):
        self.passed, self.failed = [], []
        for item in receipts or ():
            if not isinstance(item, dict):
                continue
            tool = item.get("tool", "")
            cats = tuple(item.get("capabilities") or capabilities(tool))
            text = f"{tool} {_tool_words(tool)} {item.get('summary', '')}"
            record = (cats, text)
            (self.passed if item.get("ok") else self.failed).append(record)
        self.passed_cats = {cat for cats, _ in self.passed for cat in cats}
        self.failed_cats = {cat for cats, _ in self.failed for cat in cats}

    def decide(self, category, verb):
        """返回 (是否被成功结果支持, 是否有明确失败结果)。"""
        if category not in self.passed_cats:
            failed = category in self.failed_cats or any(
                category in cats and _mentions(text, verb) for cats, text in self.failed)
            return False, failed
        if category in self.failed_cats:
            if any(category in cats and _mentions(text, verb) for cats, text in self.passed):
                return True, False
            return False, any(_mentions(text, verb) for _, text in self.failed)
        return True, False


def _question(match, text):
    prefix = text[max(0, match.start() - 32):match.start()]
    if not re.search(r"但|却|不过|然而", prefix[-8:]) and re.search(r"(?:(?:无法|不能|尚未|不足以|未能)(?:确认|判断|证明|确定|表明|认定)|没有证据(?:证明|表明)?)"
                 r"[^，。；！？：、\n]{0,12}$|(?:是否|能否确认|能否证明)[^，。；！？：、\n]{0,8}$", prefix):
        return True
    tail = text[match.end():]
    stop = re.search(r"[。！？\n]", tail)
    clause = tail[:stop.start()] if stop else tail
    if stop and stop.group(0) in "？?":
        return True
    return bool(re.search(r"(?:吗|呢|么)\s*$", clause))


def _replace(category, match, failed):
    verb = match.groupdict().get("verb") or ""
    groups = match.groupdict()
    if category == "send":
        target = _TAIL_SUFFIX.sub("", (groups.get("target") or "")).strip().lstrip("了")
        obj = (groups.get("obj") or "").strip()
        if obj:
            return (f"未能把{obj}发给{target}" if failed else f"尚未把{obj}发给{target}")
        if failed:
            return "发送未成功" + (f"（尚未发给{target}）" if target else "")
        return "尚未发送" + (f"，以下是发给{target}的拟稿" if target else "")
    if groups.get("obj"):
        obj = groups.get("obj").strip()
        return (f"未能把{obj}{verb}" if failed else f"尚未把{obj}{verb}")
    if "loc" in match.groupdict():
        loc = match.group("loc").strip()
        return (f"未能在{loc}{verb}" if failed else f"尚未在{loc}{verb}")
    return f"{verb}未成功" if failed else f"尚未{verb}"


def reconcile(text, receipts=()):
    """把没有成功回执支持的完成声明改写成未完成表述。

    返回 ``(安全文本, 问题列表)``；有成功回执支持的动作保持原文。
    """
    value = str(text or "")
    evidence = _Evidence(receipts)
    issues = []

    def handled(category):
        def replace(match):
            verb = match.groupdict().get("verb") or ""
            supported, failed = evidence.decide(category, verb)
            if supported or _question(match, match.string):
                return match.group(0)
            issues.append({"category": category, "phrase": match.group(0), "verb": verb})
            return _replace(category, match, failed)
        return replace

    for category, pattern in _PATTERNS:
        value = pattern.sub(handled(category), value)
    return value, issues


def _trigger_words():
    tokens = {"已", "已经", "已在"}
    for aux in ("", "为你", "帮你", "替你"):
        for verbs in (_SEND_VERBS, _WRITE_VERBS, _VERIFY_VERBS):
            for verb in verbs:
                tokens.add("已" + aux + verb)
                tokens.add("已经" + aux + verb)
    return tokens


_PENDING = set()
for _token in _trigger_words():
    for _index in range(1, len(_token) + 1):
        _PENDING.add(_token[:_index])


_BA_START = re.compile(r"(?:已经|已)(?:为你|帮你|替你)?把[^，。；\n：:]{0,14}$")


def _held_length(text):
    for size in range(min(len(text), 8), 0, -1):
        if text[-size:] in _PENDING:
            return size
    match = _BA_START.search(text)
    if match:
        return len(text) - match.start()
    return 0


class StreamClaimGuard:
    """流式完成声明改写：只在可能形成触发词或动词前缀时暂留少量字符。"""

    def __init__(self, emit, receipts=()):
        self.emit_callback = emit
        self.evidence = _Evidence(receipts)
        self.pending = ""
        self.context = ""
        self.chunks = []

    def _out(self, text):
        if not text:
            return
        self.context = (self.context + text)[-32:]
        self.chunks.append(text)
        if self.emit_callback is not None:
            self.emit_callback(text)

    @property
    def text(self):
        return "".join(self.chunks)

    def feed(self, chunk):
        if chunk:
            self.pending += str(chunk)
        self._process(final=False)

    def finish(self):
        self._process(final=True)
        if self.pending:
            self._out(self.pending)
            self.pending = ""

    def _process(self, *, final):
        deferred = False
        while self.pending:
            combined = self.context + self.pending
            offset = len(self.context)
            found = None
            for order, (category, pattern) in enumerate(_PATTERNS):
                for match in pattern.finditer(combined, offset):
                    if match.start() < offset:
                        continue
                    candidate = (match.start(), order, category, match)
                    if found is None or candidate[:2] < found[:2]:
                        found = candidate
                    break
            if found is None:
                break
            _, _, category, match = found
            start = match.start() - offset
            end = match.end() - offset
            if not final and match.end() >= len(combined):
                # 可能继续吃进字词或“了/好”等后缀，等下一块或结束时再改写。
                if start > 0:
                    self._out(self.pending[:start])
                    self.pending = self.pending[start:]
                deferred = True
                break
            verb = match.groupdict().get("verb") or ""
            supported, failed = self.evidence.decide(category, verb)
            if supported or _question(match, combined):
                self._out(self.pending[:end])
                self.pending = self.pending[end:]
                continue
            self._out(self.pending[:start] + _replace(category, match, failed))
            self.pending = self.pending[end:]
        if deferred and not final:
            return
        if not self.pending:
            return
        if final:
            self._out(self.pending)
            self.pending = ""
            return
        hold = _held_length(self.pending)
        emit = len(self.pending) - hold
        if emit > 0:
            self._out(self.pending[:emit])
            self.pending = self.pending[emit:]
