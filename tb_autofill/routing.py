"""V2-N：每步路由记录。只记本地计算 / 已确认规则 / 需要澄清 / 模型协助与用量，不存原文或凭据。"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from uuid import uuid4

ROUTES = ("local", "rule", "clarify", "model")
LABELS = {"local": "本地计算", "rule": "已确认规则", "clarify": "需要澄清", "model": "模型协助"}
USAGE_KEYS = ("prompt_tokens", "completion_tokens", "total_tokens")
UNKNOWN = "未知"


def path_for(store):
    return Path(store.path).with_name("routing_log.json")


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"steps": []}
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return {"steps": []}
    return data


def _write(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".attesta-routing-{uuid4().hex}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def record(store, route, *, task="order", entry="new", ok=None, error=False, pending=0,
           operations=0, calls=0, elapsed_ms=0, chars=0, usage=None, retry=False):
    """追加一条路由记录。route 必须是四类之一；usage 缺失或结构不完整时记「未知」。"""
    if route not in ROUTES:
        raise ValueError("只支持本地计算、已确认规则、需要澄清、模型协助四类路由。")
    clean_usage = {key: UNKNOWN for key in USAGE_KEYS}
    if isinstance(usage, dict):
        for key in USAGE_KEYS:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                clean_usage[key] = value
    item = {
        "id": uuid4().hex[:12],
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "task": str(task), "route": route, "entry": str(entry),
        "ok": None if ok is None else bool(ok), "error": bool(error),
        "pending": int(pending or 0), "operations": int(operations or 0), "calls": int(calls or 0),
        "elapsed_ms": int(elapsed_ms or 0), "chars": int(chars or 0), "usage": clean_usage,
        "retry": bool(retry),
    }
    path = path_for(store)
    data = _read(path)
    data["steps"].append(item)
    data["steps"] = data["steps"][-500:]
    _write(path, data)
    return item


def steps(store):
    return _read(path_for(store))["steps"]


def _new_bucket(entry=""):
    return {"entry": entry, "cases": 0, "ok": 0, "wrong": 0, "pending": 0, "operations": 0,
            "calls": 0, "elapsed_ms": 0, "chars": 0, "usage_known": 0, "usage_unknown": 0,
            "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def _add(bucket, item):
    bucket["cases"] += 1
    if item.get("ok"):
        bucket["ok"] += 1
    elif item.get("ok") is False:
        bucket["wrong"] += 1
    bucket["pending"] += item.get("pending") or 0
    bucket["operations"] += item.get("operations") or 0
    bucket["calls"] += item.get("calls") or 0
    bucket["elapsed_ms"] += item.get("elapsed_ms") or 0
    bucket["chars"] += item.get("chars") or 0
    if not item.get("calls"):
        return
    usage = item.get("usage") or {}
    if all(isinstance(usage.get(k), int) for k in USAGE_KEYS):
        bucket["usage_known"] += 1
        for key in USAGE_KEYS:
            bucket[key] += usage[key]
    else:
        bucket["usage_unknown"] += 1


def summarize(items):
    """汇总绝对值：按入口与路由分组，再给总计。没有可比基线时只给绝对值，不计算百分比。"""
    items = list(items)
    groups = {}
    for item in items:
        key = (item.get("entry") or "new", item.get("route") or "model")
        bucket = groups.setdefault(key, _new_bucket(key[0]))
        bucket["route"] = key[1]
        _add(bucket, item)
    total = _new_bucket()
    for item in items:
        _add(total, item)
    by_route = {route: _new_bucket() for route in ROUTES}
    for item in items:
        _add(by_route.setdefault(item.get("route") or "model", _new_bucket()), item)
    return {"groups": [groups[k] for k in sorted(groups)], "by_route": by_route, "total": total}


def describe(summary):
    """人类可读的绝对值表；不写「节省百分之多少」。"""
    lines = ["入口 / 路由 · 用例 · 成功 · 错误 · 待核 · 操作数 · 调用 · 耗时(ms) · 字符 · usage"]
    for bucket in summary["groups"]:
        usage = (f"未知({bucket['usage_unknown']})" if bucket["usage_unknown"] and not bucket["usage_known"]
                 else f"合计 {bucket['total_tokens']} tokens（已知 {bucket['usage_known']}，未知 {bucket['usage_unknown']}）")
        lines.append(f"{bucket['entry']} / {LABELS.get(bucket['route'], bucket['route'])} · {bucket['cases']} · "
                     f"{bucket['ok']} · {bucket['wrong']} · {bucket['pending']} · {bucket['operations']} · "
                     f"{bucket['calls']} · {bucket['elapsed_ms']} · {bucket['chars']} · {usage}")
    return "\n".join(lines)


def clear(store):
    _write(path_for(store), {"steps": []})


def model_calls(store):
    """模型协助步骤的调用次数合计（本地计算/已确认规则/需要澄清应为 0）。"""
    return sum(int(item.get("calls") or 0) for item in steps(store) if item.get("route") == "model")
