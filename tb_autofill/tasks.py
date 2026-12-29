"""本地任务记录（V2-L）：重启后可看上次算到哪并「接着办」。

只存必要字段，禁止持久化文件授权或整表：事项标识、隔离范围、目标、日期、输入指纹、口径版本、
已验证摘要、待决问题、下一步、状态。重新访问文件必须重新选择并核对指纹。
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

VERSION = 1
RULE_VERSION = "order_receipt/2026-12-30"

_MISMATCH = {
    "changed": "这张表和上次不一样（指纹已变化），旧结论不再适用，已按新表重新核对。",
    "missing": "找不到上次的文件，请重新选择。",
    "different": "这不是上次那张表，旧结论不适用，已按新表重新核对。",
}


def path_for(store):
    return Path(store.path).with_name("office_tasks.json")


def fingerprint(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".attesta-task-{uuid4().hex}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def latest(store):
    record = _read(path_for(store)).get("current")
    return record if isinstance(record, dict) and record.get("item_id") else None


def save(store, record):
    """保存/更新当前事项；只保留白名单字段，绝不写入路径授权或整表。"""
    allowed = ("item_id", "scope", "goal", "day", "day_text", "input_fingerprint", "rule_version",
               "summary", "pending", "next_step", "state", "kind", "updated")
    clean = {k: record.get(k) for k in allowed if k in record}
    if "pending" in clean:
        clean["pending"] = [{k: row[k] for k in ("row", "pending", "reason") if k in row}
                            for row in clean["pending"] if isinstance(row, dict)]
    clean.setdefault("item_id", uuid4().hex)
    clean.setdefault("rule_version", RULE_VERSION)
    clean["updated"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    path = path_for(store)
    data = _read(path)
    data["current"] = clean
    _write(path, data)
    return clean


def check(record, path):
    """重新选择文件后核对指纹：same / changed / missing / different。"""
    try:
        current = fingerprint(path)
    except OSError:
        return "missing"
    saved = record.get("input_fingerprint")
    if not saved:
        return "different"
    if current == saved:
        return "same"
    return "changed"


def mismatch_message(verdict):
    return _MISMATCH.get(verdict, "旧结论不适用，已按当前文件重新核对。")


def scope_for(app, path):
    """隔离范围：普通对话按当前会话；项目内按项目范围，不跨项目复用。"""
    from . import memory_store
    if getattr(app, "loaded_subject", None):
        try:
            return memory_store.scope(app)
        except Exception:
            return "project:" + str(app.loaded_subject)
    return "general"


def start(store, *, goal, path, day, day_text, scope="general", kind="order_receipt"):
    return save(store, {"item_id": uuid4().hex, "scope": scope, "goal": goal, "day": day,
                        "day_text": day_text, "input_fingerprint": fingerprint(path),
                        "rule_version": RULE_VERSION, "summary": "", "pending": [], "next_step": "",
                        "state": "started", "kind": kind})
