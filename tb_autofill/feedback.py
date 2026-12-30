"""V2-I：从真实使用学习表达偏好。只用用户明确选择的表达标签，可撤销、暂停、清空。

只存标签（有用/没帮助/原因枚举），不存额外聊天原文，不把事实错误当成语气票，不碰业务规则。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4
import tkinter as tk

REASONS = ("太长", "太啰嗦", "太生硬", "没说到点上", "有事实错误", "语气不喜欢")
STYLE_LABELS = {"太啰嗦": "更简洁", "太长": "更简短", "太生硬": "更自然", "语气不喜欢": "更平和"}


def path_for(store):
    return Path(store.path).with_name("feedback.sqlite3")


def _load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"items": [], "paused": False}
    if not isinstance(data, dict):
        return {"items": [], "paused": False}
    data.setdefault("items", [])
    data.setdefault("paused", False)
    return data


def _save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".attesta-feedback-{uuid4().hex}.tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def record(path, verdict, reason=""):
    """记一条标签：verdict 为 useful / not_useful；reason 只收枚举。返回记录 id。"""
    if verdict not in {"useful", "not_useful"}:
        raise ValueError("只接受有用或没帮助。")
    data = _load(path)
    item = {"id": uuid4().hex[:12], "verdict": verdict,
            "reason": reason if reason in REASONS else "", "undone": False}
    data["items"].append(item)
    _save(path, data)
    return item["id"]


def undo(path, item_id=None):
    """撤销最后一条未撤销的记录；返回撤销的条目或 None。"""
    data = _load(path)
    for item in reversed(data["items"]):
        if not item.get("undone") and (item_id is None or item["id"] == item_id):
            item["undone"] = True
            _save(path, data)
            return item
    return None


def pause(path, value=True):
    data = _load(path)
    data["paused"] = bool(value)
    _save(path, data)


def clear(path):
    _save(path, {"items": [], "paused": False})


def _effective(data):
    if data.get("paused"):
        return []
    counts = {}
    for item in data["items"]:
        if item.get("undone") or item.get("verdict") != "not_useful":
            continue
        reason = item.get("reason")
        if reason in STYLE_LABELS:
            counts[reason] = counts.get(reason, 0) + 1
    return [STYLE_LABELS[r] for r, n in counts.items() if n >= 2]


def style_hint(path):
    """只返回风格标签摘要；事实错误不算语气票。"""
    labels = _effective(_load(path))
    if not labels:
        return ""
    return "\n表达偏好（只影响措辞，不改变事实、结论和权限）：" + "、".join(labels) + "。"


def attach(chat, text):
    """在助手回复下方挂一排低调的反馈按钮；不保存回复原文。"""
    app = chat.winfo_toplevel()
    store = getattr(app, "store", None)
    if not getattr(store, "path", None):
        return None
    path = path_for(store)
    holder = tk.Frame(chat, bg=chat.cget("bg"))
    from . import theme

    def button(label, command):
        widget = tk.Button(holder, text=label, command=command, relief="flat", bg=holder["bg"],
                           fg=theme.MUTED, font=theme.font(9), bd=0, highlightthickness=0,
                           cursor="hand2", padx=4, pady=1)
        widget.pack(side="left")
        return widget

    def empty():
        for child in holder.winfo_children():
            child.destroy()

    def send(verdict, reason=""):
        item_id = record(path, verdict, reason)
        empty()
        tk.Label(holder, text=reason or "已记下", bg=holder["bg"], fg=theme.MUTED,
                 font=theme.font(9)).pack(side="left")
        button("撤销", lambda: (undo(path, item_id), choices()))

    def reason_menu():
        menu = tk.Menu(holder, tearoff=False, font=theme.font(10))
        for reason in REASONS:
            menu.add_command(label=reason, command=lambda r=reason: send("not_useful", r))
        menu.add_separator()
        menu.add_command(label="不选原因", command=lambda: send("not_useful"))
        try:
            menu.tk_popup(holder.winfo_rootx(), holder.winfo_rooty()+holder.winfo_height())
        finally:
            menu.destroy()

    def choices():
        empty()
        button("有用", lambda: send("useful"))
        button("没帮助", reason_menu)

    choices()
    chat.window_create("end", window=holder, padx=6, pady=1)
    holder.feedback = {"send": send, "undo": undo, "path": path}
    return holder


def show(app):
    """「我的表达反馈」：查看标签、撤销、暂停、清空；不显示也不保存回复原文。"""
    from tkinter import messagebox
    store = getattr(app, "store", None)
    if not getattr(store, "path", None):
        return None
    path = path_for(store)
    win = tk.Toplevel(app, bg="#FBF8F2")
    win.title("表达反馈")
    win.transient(app)
    body = tk.Frame(win, bg="#FBF8F2")
    body.pack(fill="both", expand=True, padx=16, pady=12)

    def refresh():
        for child in body.winfo_children():
            child.destroy()
        data = _load(path)
        tk.Label(body, text="我学到的表达偏好", bg="#FBF8F2", fg="#2A2118",
                 font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        labels = _effective(data)
        tk.Label(body, text="、".join(labels) or "目前没有明显倾向", bg="#FBF8F2", fg="#B5520D",
                 font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=(4, 2))
        tk.Label(body, text=("已暂停应用" if data.get("paused") else "下次对话生效")
                 + " · 只记表达标签，不保存聊天原文；事实错误不算语气票。",
                 bg="#FBF8F2", fg="#6B6257", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        bar = tk.Frame(body, bg="#FBF8F2")
        bar.pack(anchor="w", pady=8)
        tk.Button(bar, text="恢复应用" if data.get("paused") else "暂停应用", relief="flat",
                  command=lambda: (pause(path, not data.get("paused")), refresh())).pack(side="left", padx=(0, 6))
        tk.Button(bar, text="撤销上一条", relief="flat", command=lambda: (undo(path), refresh())).pack(side="left", padx=6)
        def reset():
            if messagebox.askyesno("清空记录", "将清空本机全部表达反馈标签，无法撤销。", parent=win):
                clear(path)
                refresh()
        tk.Button(bar, text="清空", relief="flat", command=reset).pack(side="left", padx=6)
        tk.Button(bar, text="关闭", relief="flat", command=win.destroy).pack(side="right")
        for item in reversed(data["items"]):
            mark = "（已撤销）" if item.get("undone") else ""
            word = "有用" if item.get("verdict") == "useful" else "没帮助"
            tk.Label(body, text=f"{word} {item.get('reason') or ''} {mark}".strip(), bg="#FBF8F2",
                     fg="#6B6257", font=("Microsoft YaHei UI", 9)).pack(anchor="w")

    refresh()
    return win
