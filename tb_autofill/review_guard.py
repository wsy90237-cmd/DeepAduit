"""C4 扩展与复核：逐层生效且可撤回的限制、独立复核与技能草稿。

限制按「全局 → 项目 → 当前任务」逐层登记并取最严格结论：任一层禁止即禁止，
撤回后立即重算；分层允许不能越过基础权限模式。独立复核重新打开产物，能发现
故意放入的金额、笔数、公式、来源或原件错误。可重复流程先形成技能草稿，经明确
确认才启用，启用后仍可撤回。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

from . import agent_checkpoints, cross_office, office

LAYERS = ("global", "project", "task")
DENY, ALLOW = "deny", "allow"
DECISIONS = (DENY, ALLOW)


class LayeredLimits:
    """逐层生效、可撤回的操作限制。"""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self._rules = {}
        if self.path and self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for layer, group in (raw.get("rules") or {}).items():
                    for key, decision in (group or {}).items():
                        if layer in LAYERS and decision in DECISIONS:
                            self._rules[(layer, key)] = decision
            except (OSError, ValueError) as exc:
                raise ValueError("权限文件无法读取，已停止操作") from exc

    def _save(self):
        if not self.path:
            return
        grouped = {layer: {} for layer in LAYERS}
        for (layer, key), decision in self._rules.items():
            grouped[layer][key] = decision
        agent_checkpoints.write_json(self.path, {"version": 1, "rules": grouped})

    def set(self, layer, key, decision):
        if layer not in LAYERS:
            raise ValueError("未知限制层级")
        if decision not in DECISIONS:
            raise ValueError("限制决定只能是 deny 或 allow")
        key = str(key or "").strip()
        if not key:
            raise ValueError("缺少操作名称")
        self._rules[(layer, key)] = decision
        self._save()
        return True

    def revoke(self, layer=None, key=None):
        """撤回某层/某操作的限制；至少一个筛选条件，返回撤回条数。"""
        if layer is None and key is None:
            return 0
        targets = [item for item in self._rules
                   if (layer is None or item[0] == layer) and (key is None or item[1] == key)]
        for item in targets:
            del self._rules[item]
        if targets:
            self._save()
        return len(targets)

    def decisions(self, key):
        return {layer: self._rules.get((layer, key)) for layer in LAYERS}

    def can(self, key, layer=None):
        """逐层取最严格结论：从全局到当前层任一层 deny 即 False；有 allow 且无 deny 为 True；否则 None。"""
        end = LAYERS.index(layer) if layer in LAYERS else len(LAYERS) - 1
        values = [self._rules.get((item, key)) for item in LAYERS[:end + 1]]
        if DENY in values:
            return False
        if ALLOW in values:
            return True
        return None

    def deny(self, key, layer=None):
        return self.can(key, layer) is False


def guarded_allow(limits, policy, action, details="", confirm=None, layer=None):
    """基础权限与逐层限制同时放行才允许；分层允许不能越过基础权限模式。"""
    if limits is not None and limits.can(action, layer) is False:
        return False
    return policy.allow(action, details, confirm)


def _cell_values(path):
    from openpyxl import load_workbook
    book = load_workbook(path, data_only=False, keep_links=False)
    try:
        sheet = book.active
        rows = [[cell.value for cell in row] for row in sheet.iter_rows()]
        notes = ""
        if "复核说明" in book.sheetnames:
            notes = "\n".join(" ".join(str(v or "") for v in row)
                              for row in book["复核说明"].iter_rows(values_only=True))
        return rows, notes, list(book.sheetnames)
    finally:
        book.close()


def audit_artifact(path, *, expected_rows=None, expected_amounts=None, expected_sources=None,
                   expected_formulas=None, original_path=None, original_fingerprint=None,
                   amount_column=None):
    """独立重新打开产物核对；返回逐项结论与错误列表，可发现故意放入的错误。"""
    path = Path(path)
    findings, errors = [], []
    if not path.is_file():
        return {"ok": False, "errors": ["找不到产物文件"], "findings": findings}
    try:
        if path.suffix.lower() == ".xlsx":
            rows, notes, sheets = _cell_values(path)
            body = "\n".join(" ".join("" if v is None else str(v) for v in row) for row in rows)
            header = [str(v or "").strip() for v in rows[0]] if rows else []
            data_rows = [row for row in rows[1:] if any(v is not None for v in row)]
            text = body + "\n" + notes
        else:
            body = office.read(path)
            notes, sheets, header, data_rows = "", [], [], []
            text = body
        findings.append("产物可独立重新打开")
    except Exception as exc:  # noqa: BLE001 - 打开失败须转成复核错误
        return {"ok": False, "errors": ["产物无法打开：" + str(exc)[:200]], "findings": findings}

    if expected_rows is not None:
        actual = len(data_rows) if path.suffix.lower() == ".xlsx" else len(body.splitlines())
        if actual != expected_rows:
            errors.append(f"笔数不符：期望 {expected_rows}，实际 {actual}")
        else:
            findings.append(f"笔数一致（{actual}）")
    if expected_amounts is not None:
        def _number(value):
            try:
                return float(str(value).replace(",", ""))
            except (TypeError, ValueError):
                return None

        def _text_of(value):
            number = _number(value)
            return f"{number:g}" if number is not None else str(value)

        if path.suffix.lower() == ".xlsx" and amount_column and amount_column in header:
            col = header.index(amount_column)
            values = [_number(row[col]) for row in data_rows if col < len(row) and row[col] is not None]
            total = sum(v for v in values if v is not None)
            totals = {"合计", "总计", "总额"}
            missing = [f"{k}={v}" for k, v in expected_amounts.items()
                       if k not in totals and _text_of(v) not in text]
            total_mismatch = any(abs(total - (_number(v) or 0)) > 1e-6
                                 for k, v in expected_amounts.items() if k in totals)
            if missing or total_mismatch:
                errors.append("金额核对不符：" + ("、".join(missing) if missing else f"合计 {total:g}"))
            else:
                findings.append("金额独立回读一致")
        else:
            missing = [f"{k}={v}" for k, v in expected_amounts.items() if _text_of(v) not in text]
            if missing:
                errors.append("金额核对不符：" + "、".join(missing))
            else:
                findings.append("金额独立回读一致")
    if expected_formulas is not None:
        if path.suffix.lower() != ".xlsx":
            errors.append("无法在非 xlsx 产物中核对公式")
        else:
            from openpyxl import load_workbook
            book = load_workbook(path, data_only=False, keep_links=False)
            try:
                ok = True
                for cell_ref, formula in expected_formulas.items():
                    actual = book.active[cell_ref].value
                    if str(actual or "") != str(formula):
                        errors.append(f"公式不符 {cell_ref}：期望 {formula}，实际 {actual}")
                        ok = False
                if ok:
                    findings.append("公式逐格核对一致")
            finally:
                book.close()
    for source in expected_sources or ():
        if str(source) not in text:
            errors.append(f"缺少来源标注：{source}")
    if expected_sources:
        findings.append("来源标注核对一致")
    if original_path is not None or original_fingerprint is not None:
        target = Path(original_path) if original_path is not None else None
        if target is None or not target.is_file():
            errors.append("找不到原件，无法核对是否被改动")
        else:
            now = cross_office.fingerprint(target)
            expected = (original_fingerprint.get("sha256")
                        if isinstance(original_fingerprint, dict) else original_fingerprint)
            if expected and now["sha256"] != str(expected):
                errors.append("原件指纹已变化，产物不可采信")
            else:
                findings.append("原件指纹未变化")
    return {"ok": not errors, "errors": errors, "findings": findings, "sheets": sheets}


class SkillDrafts:
    """可重复流程先生成草稿，经明确确认才启用，启用后可撤回。"""

    def __init__(self, path):
        self.path = Path(path)
        self.records = {}
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self.records = raw.get("skills") or {}
            except (OSError, ValueError):
                self.records = {}

    def _save(self):
        agent_checkpoints.write_json(self.path, {"version": 1, "skills": self.records})

    def draft(self, name, steps, *, source="", limitations=()):
        name = str(name or "").strip()[:120]
        if not name or not isinstance(steps, list) or not steps:
            raise ValueError("技能草稿需要名称和至少一步流程")
        record = {"name": name, "steps": [str(s)[:300] for s in steps],
                  "source": str(source or "")[:300],
                  "limitations": [str(s)[:300] for s in limitations],
                  "status": "draft", "id": uuid4().hex[:12]}
        self.records[name] = record
        self._save()
        return record

    def peek(self, name):
        return self.records.get(str(name))

    def list(self, status=None):
        items = list(self.records.values())
        return [item for item in items if not status or item["status"] == status]

    def approve(self, name, *, confirm=False):
        record = self.records.get(str(name))
        if not record or record["status"] != "draft":
            return False
        if not confirm:
            return False
        record["status"] = "active"
        self._save()
        return True

    def revoke(self, name):
        record = self.records.get(str(name))
        if not record or record["status"] == "revoked":
            return False
        record["status"] = "revoked"
        self._save()
        return True

    def active(self):
        return self.list("active")


def default_limits_path():
    return agent_checkpoints.data_dir() / "limits.json"


class ScopedPolicy:
    """Capture the current project and conversation before leaving the UI thread."""
    def __init__(self, base, app):
        from hashlib import sha256
        self.base = base
        directory = Path(app.store.path).parent / "agent"
        project = repr(getattr(app, "loaded_subject", None))
        thread = str(getattr(app, "memory_thread", None) or "default")
        def scoped(value):
            return sha256(value.encode()).hexdigest()[:32]
        self.paths = {"global": directory / "limits.json",
                      "project": directory / ("project-" + scoped(project) + ".json"),
                      "task": directory / ("thread-" + scoped(project + "/" + thread) + ".json")}
        self.skills_path = directory / ("skills-" + scoped(project) + ".json")

    @property
    def mode(self):
        return self.base.mode

    def allow(self, action, details="", confirm=None):
        try:
            for path in self.paths.values():
                if LayeredLimits(path).deny(action):
                    return False
        except (OSError, ValueError, TypeError, AttributeError):
            return False
        return self.base.allow(action, details, confirm)

    def guidance(self, question):
        lines = []
        import re
        for item in SkillDrafts(self.skills_path).active():
            if re.search(r"@" + re.escape(item["name"]) + r"(?=$|[\s，。；、：])", question):
                lines.append(item["name"] + "：" + "；".join(item["steps"] + item["limitations"]))
        return ("\n用户选用的流程，仅供参考，不授予操作权限。\n" + "\n".join(lines)) if lines else ""


def manage(app):
    import tkinter as tk
    from tkinter import ttk, simpledialog
    from . import permissions, dialogs
    if app.busy or app.agent_running:
        return dialogs.showinfo("任务进行中", "请在任务结束后调整限制。", parent=app)
    policy = permissions.policy(app)
    win = tk.Toplevel(app)
    win.title("操作限制与项目流程")
    win.transient(app)
    win.grab_set()
    panel = ttk.Frame(win, padding=16)
    panel.pack(fill="both", expand=True)
    layers = {"全局": "global", "当前项目": "project", "当前对话": "task"}
    actions = {"创建文件": "create", "删除文件": "delete", "移动文件": "move",
               "桌面操作": "desktop", "执行脚本": "script", "发送工具结果": "remote"}
    ttk.Label(panel, text="任一层禁止即生效。解除限制仍保留基础权限。").pack(anchor="w")
    bar = ttk.Frame(panel)
    bar.pack(fill="x", pady=8)
    layer = ttk.Combobox(bar, values=list(layers), state="readonly", width=12)
    action = ttk.Combobox(bar, values=list(actions), state="readonly", width=14)
    for combo in (layer, action):
        combo.current(0)
        combo.pack(side="left", padx=3)
    info = ttk.Label(panel)
    info.pack(anchor="w")

    def refresh(*_):
        blocked = [label for label, key in layers.items()
                   if LayeredLimits(policy.paths[key]).deny(actions[action.get()])]
        info.configure(text="禁止范围：" + ("、".join(blocked) or "无"))

    def change(deny):
        key = layers[layer.get()]
        limits = LayeredLimits(policy.paths[key])
        if deny:
            limits.set(key, actions[action.get()], DENY)
        else:
            limits.revoke(key, actions[action.get()])
        refresh()

    action.bind("<<ComboboxSelected>>", refresh)
    ttk.Button(bar, text="禁止", command=lambda: change(True)).pack(side="left")
    ttk.Button(bar, text="解除本层限制", command=lambda: change(False)).pack(side="left")
    refresh()
    ttk.Separator(panel).pack(fill="x", pady=12)
    ttk.Label(panel, text="项目流程 · 启用后，在消息中输入 @流程名 调用。").pack(anchor="w")
    box = tk.Listbox(panel, width=62, height=7, exportselection=False)
    box.pack(fill="both", expand=True, pady=6)
    skills = SkillDrafts(policy.skills_path)
    labels = {"draft": "草稿", "active": "已启用", "revoked": "已撤回"}

    def redraw():
        box.delete(0, "end")
        for item in skills.list():
            box.insert("end", labels[item["status"]] + "   @" + item["name"])

    def edit(op):
        if op == "draft":
            name = (simpledialog.askstring("新建流程", "名称（不含 @）", parent=win) or "").strip()
            if not name or len(name) > 60 or skills.peek(name):
                return
            steps = simpledialog.askstring("新建流程", "用中文分号分隔各步。不要写入密钥。", parent=win)
            parts = [v.strip() for v in (steps or "").split("；") if v.strip()]
            if parts:
                skills.draft(name, parts)
        elif box.curselection():
            item = skills.list()[box.curselection()[0]]
            name = item["name"]
            if op == "revoke":
                skills.revoke(name)
            elif item["status"] == "draft" and dialogs.askyesno(
                    "确认启用 " + name, "\n".join(item["steps"]), parent=win):
                skills.approve(name, confirm=True)
        redraw()

    redraw()
    for label, op in (("新增草稿", "draft"), ("查看并启用", "approve"), ("撤回", "revoke")):
        ttk.Button(panel, text=label, command=lambda k=op: edit(k)).pack(side="left", padx=3)
