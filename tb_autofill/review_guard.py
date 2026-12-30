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
            except (OSError, ValueError):
                self._rules = {}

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
