"""V2-M：让用户看到它学会了什么。业务规则只用受限字段和枚举，与表达偏好分开。

- 「这次不算配送费」只改本次；「今天不算」限定业务日；「以后都不算」先展示范围，经明确保存后
  只对本店同类事项生效。无法识别店铺就只给「仅本次」或要求选范围。
- 当前明确指令优先：临时覆盖到期恢复长期规则；反向临时覆盖（这次要算配送费）也生效。
- 规则不改原表、不改已导出文件。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

FIELDS = ("delivery", "refund")  # 只允许这两类受限字段
LABELS = {"delivery": "配送费", "refund": "退款"}


def path_for(store):
    return Path(store.path).with_name("business_rules.json")


def _load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"rules": []}
    if not isinstance(data, dict):
        return {"rules": []}
    data.setdefault("rules", [])
    return data


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".attesta-rules-{uuid4().hex}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def parse(text):
    """从口语里取规则意图。返回 None 或 {field, mode, value, saved?}：
    mode = 'this' 本次 / 'day' 当天 / 'always' 以后（需确认保存）。
    反向临时覆盖：「这次要算配送费」→ field=delivery, value=False。
    """
    value = str(text or "").replace(" ", "")
    field = None
    for key, words in (("delivery", ("配送费", "运费")), ("refund", ("退款",))):
        if any(w in value for w in words):
            if field:
                return None
            field = key
    if not field:
        return None
    negative = any(w in value for w in ("不算", "别算", "不要算", "不计", "去掉", "扣除", "不计算"))
    positive = any(w in value.replace("不要算", "").replace("不计入", "") for w in ("要算", "算上", "计入", "加上", "包含"))
    if negative and positive:
        return None
    if not negative and not positive:
        return None
    want = positive and not negative
    if any(w in value for w in ("以后", "今后", "永远", "长期", "一直")):
        mode = "always"
    elif any(w in value for w in ("今天", "今日", "当天", "这天")):
        mode = "day"
    else:
        mode = "this"
    return {"field": field, "mode": mode, "value": want}


def add(path, *, field, scope, value=False, mode="always"):
    """保存长期规则（以后）；scope 为店铺/同类事项标识。只收受限字段与布尔值。"""
    if field not in FIELDS:
        raise ValueError("只支持配送费和退款两类规则。")
    data = _load(path)
    for item in data["rules"]:
        if item["field"] == field and item["scope"] == scope:
            item["value"] = bool(value)
            item["active"] = True
            _save(path, data)
            return item
    item = {"id": uuid4().hex[:10], "field": field, "scope": str(scope), "value": bool(value),
            "mode": "always", "active": True}
    data["rules"].append(item)
    _save(path, data)
    return item


def rules(path):
    return [item for item in _load(path)["rules"] if item.get("active")]


def active_for(path, scope, field):
    for item in _load(path)["rules"]:
        if item.get("active") and item["field"] == field and item["scope"] == scope:
            return item
    return None


def undo_last(path):
    data = _load(path)
    for item in reversed(data["rules"]):
        if item.get("active"):
            item["active"] = False
            _save(path, data)
            return item
    return None


def forget(path, rule_id=None):
    data = _load(path)
    if rule_id is None:
        data["rules"] = []
    else:
        data["rules"] = [item for item in data["rules"] if item["id"] != rule_id]
    _save(path, data)


def clear(path):
    _save(path, {"rules": []})


def scope_key(path, shop=None):
    """规则范围：能识别店铺就用店铺；识别不到返回 None（只允许仅本次或先选范围）。"""
    if shop:
        return "shop:" + str(shop)
    return None


def describe(rule):
    word = "不算" if not rule["value"] else "要算"
    return f"{LABELS[rule['field']]} {word}（范围：{rule['scope']}）"


def apply_instruction(store_path, text, *, scope, day, today=None):
    """把一句规则口令落成一次有效规则；返回 {kind, field, value, saved, rule, scope} 或 None。

    调用方负责：仅本次/当天只影响当前这次计算；以后要先展示范围并确认保存才落盘。
    当前明确指令优先：反向临时覆盖在本次计算里压过长期规则。
    """
    from datetime import date as _date
    intent = parse(text)
    if not intent:
        return None
    today = today or _date.today()
    path = path_for(type("S", (), {"path": store_path})())
    result = {"field": intent["field"], "value": intent["value"], "mode": intent["mode"],
              "scope": scope, "day": day, "saved": False, "rule": None}
    if intent["mode"] == "always":
        if not scope:
            result["needs_scope"] = True
            return result
        result["rule"] = add(path, field=intent["field"], scope=scope, value=intent["value"])
        result["saved"] = True
    return result


def effective_exclude(store_path, *, scope, day, instruction=None):
    """当前应排除的类别集合：长期规则 + 当前口令（当前明确指令优先，可反向覆盖）。"""
    path = path_for(type("S", (), {"path": store_path})())
    excluded = set()
    for field in FIELDS:
        rule = active_for(path, scope, field) if scope else None
        if rule and rule["value"] is False:
            excluded.add(field)
    if instruction:
        if instruction["value"] is False:
            excluded.add(instruction["field"])
        else:
            excluded.discard(instruction["field"])
    return excluded
