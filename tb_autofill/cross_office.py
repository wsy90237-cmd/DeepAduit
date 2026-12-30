"""C2 授权目录内的跨软件任务编排。

先覆盖 WPS/Excel 兼容的 xlsx 与 Word/PDF/PPT/TXT：从授权目录中的来源取数，
生成新文件（不覆盖原件），独立回读核对，结束时确认原件指纹未变。失败时给出
明确的弹窗与阻塞诊断，支持撤销本次生成的产物或保留原件；检查点可查看与续作。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from . import agent_checkpoints, office

SUPPORTED = set(office.FORMATS)
APP_LABELS = {
    ".xlsx": "WPS/Excel 表格", ".docx": "WPS/Word 文字",
    ".pptx": "WPS/PPT 演示", ".pdf": "PDF 阅读器", ".txt": "纯文本",
}
POPUP_HINTS = {
    "occupied": "WPS/Excel 可能弹出「文件正在使用，是否以只读方式打开」或「无法保存，文件被占用」。",
    "readonly": "可能弹出「文件为只读，不能保存」或「请另存为新文件」。",
    "encrypted": "可能弹出「请输入密码」或「文件格式与扩展名不符」。",
    "corrupt": "可能弹出「文件已损坏」或「无法打开此文件」。",
    "oversize": "可能弹出「文件过大，无法打开」或长时间无响应。",
    "missing": "可能弹出「找不到文件」或「路径不存在」。",
    "columns": "表头与预期不符；请核对首行分组列与金额列。",
    "blocked": "目标文件可能正被占用或没有写入权限。",
}


class CrossOfficeError(Exception):
    """带弹窗与阻塞说明的跨软件任务错误。"""

    def __init__(self, message, *, kind="blocked", popup="", suggestion=""):
        super().__init__(message)
        self.kind = kind
        self.popup = popup or POPUP_HINTS.get(kind, "")
        self.suggestion = suggestion


def diagnose(exc, path=None):
    """把底层异常翻译成可执行的弹窗与失败诊断，不吞掉原始原因。"""
    text = str(exc or "")
    lower = text.lower()
    kind = "blocked"
    if isinstance(exc, PermissionError) or "permission" in lower or "in use" in lower or "being used" in lower:
        kind = "occupied"
    elif isinstance(exc, FileNotFoundError) or "no such file" in lower:
        kind = "missing"
    elif isinstance(exc, FileExistsError):
        kind = "occupied"
    elif ("password" in lower or "encrypt" in lower or "not a zip file" in lower
          or "badzip" in lower or "密码" in text):
        kind = "encrypted"
    elif "16 mb" in lower or "过大" in text:
        kind = "oversize"
    elif "损坏" in text or "unsupported" in lower or "invalidfile" in lower:
        kind = "corrupt"
    elif ("分组列" in text or "金额列" in text or "表头" in text or "合计行" in text
          or "金额无法确认" in text or "缺列" in text):
        kind = "columns"
    elif "只读" in text or "read-only" in lower:
        kind = "readonly"
    suggestion = {
        "occupied": "关闭正在打开该文件的 WPS/Office 窗口，或换一个输出文件名后重试。",
        "readonly": "不要直接改原件；另存为新文件后再处理。",
        "encrypted": "需要用户在本机输入密码，不能代填或绕过。",
        "corrupt": "先在原软件中打开确认文件可用，再重新发起。",
        "oversize": "请拆分文件或只处理授权目录内的较小文件。",
        "missing": "确认文件仍在授权目录中，未被移动或改名。",
        "columns": "核对首行列名，或改用整表读取并说明限制。",
        "blocked": "检查文件及参数后重试；已生成的产物会先核对再决定是否重复写入。",
    }.get(kind, "检查文件及参数后重试。")
    return {"kind": kind, "message": text[:400],
            "popup": POPUP_HINTS.get(kind, ""), "suggestion": suggestion,
            "path": str(path) if path else ""}


def fingerprint(path):
    """来源指纹：内容 SHA-256、大小与修改时间，用于确认原件未被改动。"""
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    stat = path.stat()
    return {"sha256": digest.hexdigest(), "size": stat.st_size, "mtime": stat.st_mtime}


def _same_fingerprint(first, second):
    return bool(first) and bool(second) and first["sha256"] == second["sha256"]


def default_checkpoint_dir():
    return agent_checkpoints.data_dir() / "cross_office"


def _task_path(checkpoint_dir, task_id):
    return Path(checkpoint_dir) / f"{task_id}.json"


def _task_id(source, output, fingerprint_record):
    raw = f"{source.resolve()}|{output.resolve()}|{fingerprint_record['sha256']}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def validate_paths(root, source_name, output_name, question=""):
    """校验授权目录、来源存在、输出类型与不覆盖原件。"""
    root = Path(root).resolve()
    if not root.is_dir():
        raise CrossOfficeError("授权目录不可用。", kind="missing")
    source = office.target(root, str(source_name or ""))
    output = office.target(root, str(output_name or ""))
    if not source.is_file():
        raise CrossOfficeError(f"找不到来源文件 {source.name}。", kind="missing", path=source)
    if output.suffix.lower() not in SUPPORTED:
        raise CrossOfficeError("不支持的输出格式。", kind="corrupt", path=output)
    if output.resolve() == source.resolve():
        raise CrossOfficeError("输出不能覆盖原件，请另取文件名。", kind="readonly", path=output)
    if output.exists() and output.stat().st_nlink != 1:
        raise CrossOfficeError("输出文件为链接，已停止。", kind="blocked", path=output)
    if question and str(output_name) not in question:
        raise CrossOfficeError("输出文件名需来自用户明确要求，未写入任何文件。", kind="blocked")
    return root, source, output


def _cross_app(source, output):
    return f"{APP_LABELS.get(source.suffix.lower(), source.suffix)} → {APP_LABELS.get(output.suffix.lower(), output.suffix)}"


def _read_source(source, group, amount, cancelled=None):
    """从来源取数；能全表聚合则给出精确汇总，否则只取整表节选并声明限制。"""
    ext = source.suffix.lower()
    if ext == ".xlsx" and group and amount:
        title, count, sums = office.group_sum(source, group, amount, cancelled)
        return {"mode": "group_sum", "sheet": title, "count": count,
                "group": group, "amount": amount,
                "sums": {k: float(v) for k, v in sums.items()},
                "limitations": []}
    body = office.read(source)
    limited = body.startswith("【仅节选")
    return {"mode": "excerpt", "body": body, "count": 0, "sums": {},
            "limitations": (["来源为节选，不能作为全表汇总依据；请核对原件。"] if limited else [])}


def _notes_for_output(source, output, title, limitations):
    items = list(limitations)
    items.append("原件未修改；本文件由本地任务生成，结论需人工复核。")
    return [
        title or f"{source.name} 跨软件交付",
        f"来源：{source.name}（{_cross_app(source, output)}）",
        *("限制：" + item for item in items),
        "原件未修改",
    ]


def _rows_for_output(data, title, source, output):
    if output.suffix.lower() == ".xlsx":
        rows = [[data.get("group") or "项目", data.get("amount") or "内容"]]
        if data["mode"] == "group_sum":
            rows.extend([[key, value] for key, value in data["sums"].items()])
        else:
            rows.extend([[f"第{i}行", line] for i, line in enumerate(data["body"].splitlines(), 1)])
        return rows
    lines = []
    if data["mode"] == "group_sum":
        lines.append(f"工作表「{data['sheet']}」共 {data['count']} 行明细，按{data['group']}汇总{data['amount']}。")
        for key, value in data["sums"].items():
            lines.append(f"{key}\t{value:g}")
        lines.append(f"合计\t{sum(data['sums'].values()):g}")
    else:
        lines.extend(data["body"].splitlines())
    return [[line] for line in lines]


def _create_output(output, rows, notes):
    """生成新文件；xlsx 附「复核说明」工作表，其余格式把说明写入正文。"""
    ext = output.suffix.lower()
    if ext != ".xlsx":
        return office.create(output, [[line] for line in notes] + rows)
    import io
    from openpyxl import Workbook
    book = Workbook()
    for row in rows:
        book.active.append(row)
    sheet = book.create_sheet("复核说明")
    for line in notes:
        sheet.append([line])
    stream = io.BytesIO()
    book.save(stream)
    with output.open("xb") as handle:
        handle.write(stream.getvalue())
    office.check_archive(output)
    return office.read(output)


def _notes_text(output_path):
    if output_path.suffix.lower() != ".xlsx":
        return ""
    from openpyxl import load_workbook
    book = load_workbook(output_path, data_only=True, read_only=True, keep_links=False)
    try:
        if "复核说明" not in book.sheetnames:
            return ""
        return "\n".join(" ".join(str(v or "") for v in row)
                         for row in book["复核说明"].iter_rows(values_only=True))
    finally:
        book.close()


def verify_output(output_path, data, source, title=""):
    """独立重新打开输出文件核对内容；返回逐项核对结果。"""
    output_path = Path(output_path)
    checks = []
    issues = []
    try:
        body = office.read(output_path)
        notes = _notes_text(output_path) or body
        checks.append("文件可独立重新打开")
    except Exception as exc:  # noqa: BLE001 - 回读失败须转成核对结论
        diag = diagnose(exc, output_path)
        return {"ok": False, "checks": checks, "issues": [diag["message"]], "popup": diag["popup"]}
    if title and title not in notes:
        issues.append("输出中缺少标题")
    if source.name not in notes:
        issues.append("输出中缺少来源文件名")
    if "限制：" not in notes:
        issues.append("输出中缺少限制说明")
    if "原件未修改" not in notes:
        issues.append("输出中缺少原件保留声明")
    if data["mode"] == "group_sum":
        if output_path.suffix.lower() == ".xlsx":
            try:
                _, count, sums = office.group_sum(output_path, data["group"], data["amount"])
                if count != len(data["sums"]) or {k: float(v) for k, v in sums.items()} != data["sums"]:
                    issues.append("回读分组或金额与来源不一致")
                else:
                    checks.append("分组与金额独立回读一致")
            except Exception as exc:  # noqa: BLE001
                issues.append("回读聚合失败：" + str(exc))
        else:
            for key, value in data["sums"].items():
                if key not in body or f"{value:g}" not in body:
                    issues.append(f"回读缺少汇总项 {key}")
                    break
            else:
                checks.append("分组与金额独立回读一致")
    return {"ok": not issues, "checks": checks, "issues": issues, "popup": ""}


def _record(root, source, output, fp, data, title, status, **extra):
    record = {
        "version": 1, "kind": "cross_office", "status": status,
        "authorized_root": str(root), "source": str(source), "output": str(output),
        "cross_app": _cross_app(source, output),
        "source_fingerprint": fp,
        "group": data.get("group"), "amount": data.get("amount"),
        "title": title or "", "limitations": list(data["limitations"]),
        "steps": [], "updated_at": time.time(),
    }
    record.update(extra)
    return record


def _save(checkpoint_dir, task_id, record):
    path = _task_path(checkpoint_dir, task_id)
    agent_checkpoints.save_task(path, record)
    return path


def _message(record):
    head = f"{record['cross_app']}：{Path(record['source']).name} → {Path(record['output']).name}"
    if record["status"] == "awaiting_confirmation":
        return head + "\n等待确认写入；确认后将重读来源并核对原件指纹。"
    if record["status"] == "blocked":
        diag = record.get("diagnostic") or {}
        return head + f"\n已停止：{diag.get('message', '未知原因')}\n" \
                      + (f"可能出现的弹窗：{diag.get('popup')}\n" if diag.get("popup") else "") \
                      + f"建议：{diag.get('suggestion', '检查文件后重试。')}"
    if record["status"] == "done":
        return head + "\n已写入并独立回读核对；原件未修改，可按需撤销本次产物。"
    return head + f"\n状态：{record['status']}"


def find_tasks(checkpoint_dir=None, *, output_name=None, task_id=None):
    directory = Path(checkpoint_dir) if checkpoint_dir else default_checkpoint_dir()
    if not directory.is_dir():
        return []
    found = []
    for path in sorted(directory.glob("*.json")):
        try:
            record = agent_checkpoints.load_task(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        if record.get("kind") != "cross_office":
            continue
        if output_name and Path(record.get("output", "")).name != output_name:
            continue
        if task_id and path.stem != task_id:
            continue
        found.append((path, record))
    return found


def describe_task(record):
    return _message(record)


def _write_and_verify(root, source, output, fp, data, title, checkpoint_dir, task_id, cancelled):
    if cancelled and cancelled.is_set():
        raise CrossOfficeError("已停止，未写入任何文件。", kind="blocked")
    # 写入前先核对来源指纹：暂停期间原件变化则拒绝取数与写入。
    if not _same_fingerprint(fp, fingerprint(source)):
        raise CrossOfficeError("来源在暂停期间发生变化，请重新复核后再生成。", kind="blocked")
    rows = _rows_for_output(data, title, source, output)
    notes = _notes_for_output(source, output, title, data["limitations"])
    if output.exists():
        raise CrossOfficeError(f"输出文件 {output.name} 已存在，未覆盖。", kind="occupied")
    else:
        try:
            _create_output(output, rows, notes)
        except Exception as exc:  # noqa: BLE001 - 统一转成带弹窗提示的诊断
            diag = diagnose(exc, output)
            raise CrossOfficeError(diag["message"], kind=diag["kind"],
                                   popup=diag["popup"], suggestion=diag["suggestion"]) from exc
        checks = verify_output(output, data, source, title)
    if not checks["ok"]:
        raise CrossOfficeError("输出已写入但回读不一致：" + "；".join(checks["issues"]),
                               kind="corrupt", popup=checks.get("popup", ""))
    if not _same_fingerprint(fp, fingerprint(source)):
        raise CrossOfficeError("写入期间原件发生变化，请人工复核原件与产物。", kind="blocked")
    from .review_guard import audit_artifact
    extra = {}
    if output.suffix.lower() == ".xlsx" and data["mode"] == "group_sum":
        extra = dict(expected_rows=len(data["sums"]), amount_column=data["amount"],
                     expected_amounts={"合计": sum(data["sums"].values())})
    audit = audit_artifact(output, original_path=source, original_fingerprint=fp,
                           expected_sources=[source.name], **extra)
    if not audit["ok"]:
        raise CrossOfficeError("独立复核失败：" + "；".join(audit["errors"]), kind="corrupt")
    return {"verified": True, "checks": checks["checks"] + audit["findings"],
            "output_sha256": fingerprint(output)["sha256"]}


def _execute(record, checkpoint_dir, cancelled=None):
    root, source, output = validate_paths(
        Path(record["authorized_root"]), Path(record["source"]).name,
        Path(record["output"]).name)
    fp = record["source_fingerprint"]
    try:
        data = _read_source(source, record.get("group"), record.get("amount"), cancelled)
        outcome = _write_and_verify(root, source, output, fp, data, record.get("title", ""),
                                    checkpoint_dir, _task_id(source, output, fp), cancelled)
    except CrossOfficeError as exc:
        record["status"] = "blocked"
        record["diagnostic"] = diagnose(exc, output)
        record["steps"].append({"step": "写入与回读", "status": "blocked", "error": str(exc)})
        record["updated_at"] = time.time()
        return record
    record["status"] = "done"
    record["data"] = data
    record["verified"] = True
    record["created_here"] = True
    record["undo_token"] = outcome["output_sha256"]
    record["steps"].append({"step": "写入与回读", "status": "done", "checks": outcome["checks"]})
    record["updated_at"] = time.time()
    return record


def _completed(record):
    output = Path(record["output"])
    if (not output.is_file() or fingerprint(output)["sha256"] != record.get("undo_token")
            or not Path(record["source"]).is_file()
            or not _same_fingerprint(record["source_fingerprint"], fingerprint(Path(record["source"])))):
        return dict(record, status="blocked", verified=False, diagnostic={"message": "来源或产物缺失或变化，请重新复核。"})
    return record


def run(source_name, output_name, *, root, group=None, amount=None, title="",
        confirm=False, checkpoint_dir=None, policy=None, cancelled=None, question=""):
    """创建或继续跨软件任务；未明确确认时先返回计划与待确认项。"""
    directory = Path(checkpoint_dir) if checkpoint_dir else default_checkpoint_dir()
    try:
        root, source, output = validate_paths(root, source_name, output_name, question)
    except CrossOfficeError as exc:
        return {"status": "blocked", "diagnostic": diagnose(exc), "message": str(exc)}
    if policy is not None and not policy.allow("create"):
        return {"status": "blocked", "diagnostic": diagnose(PermissionError("只读模式不能写入"), output),
                "message": "只读模式不能写入文件。"}
    fp = fingerprint(source)
    task_id = _task_id(source, output, fp)
    path = _task_path(directory, task_id)
    if path.is_file():
        try:
            record = agent_checkpoints.load_task(path)
        except (OSError, ValueError, json.JSONDecodeError):
            record = None
        if record and record.get("kind") == "cross_office":
            if (Path(record["authorized_root"]).resolve() != root or Path(record["source"]) != source
                    or Path(record["output"]) != output):
                raise CrossOfficeError("检查点目录不符", kind="blocked")
            if record.get("status") == "done":
                return _completed(record)
            if confirm:
                record = _execute(record, directory, cancelled)
                _save(directory, task_id, record)
                return record
            return record
    try:
        data = _read_source(source, group, amount, cancelled)
    except (ValueError, OSError) as exc:
        diag = diagnose(exc, source)
        record = _record(root, source, output, fp, {"mode": "excerpt", "body": "", "count": 0,
                                                    "sums": {}, "limitations": []}, title, "blocked",
                         diagnostic=diag)
        record["steps"].append({"step": "读取来源", "status": "blocked", "error": diag["message"]})
        _save(directory, task_id, record)
        return record
    record = _record(root, source, output, fp, data, title,
                     "done" if confirm else "awaiting_confirmation")
    record["steps"].append({"step": "读取来源", "status": "done",
                            "mode": data["mode"], "rows": data["count"]})
    if confirm:
        record = _execute(record, directory, cancelled)
    _save(directory, task_id, record)
    return record


def resume(checkpoint_path, *, confirmed=False, cancelled=None):
    """从检查点继续；未确认只返回计划，确认后核对来源并执行。"""
    path = Path(checkpoint_path)
    record = agent_checkpoints.load_task(path)
    if record.get("kind") != "cross_office":
        raise ValueError("不是跨软件任务检查点。")
    if record.get("status") == "done":
        return _completed(record)
    if confirmed:
        record = _execute(record, path.parent, cancelled)
        _save(path.parent, path.stem, record)
    return record


def undo(output_name, *, root, checkpoint_dir=None, policy=None, confirm=None, question=""):
    """撤销本次生成的产物；只删除检查点登记且指纹匹配的文件，原件始终保留。"""
    directory = Path(checkpoint_dir) if checkpoint_dir else default_checkpoint_dir()
    root = Path(root).resolve()
    matches = [(p, r) for p, r in find_tasks(directory, output_name=str(output_name))
               if Path(r["authorized_root"]).resolve() == root and r.get("created_here")
               and Path(r["output"]).resolve().parent == root and Path(r["source"]).resolve().parent == root
               and r.get("status") == "done"]
    if len(matches) != 1:
        return {"status": "blocked", "message": "找不到该产物对应的跨软件任务记录，未删除任何文件。"}
    path, record = matches[-1]
    if record.get("status") != "done" or not record.get("undo_token"):
        return {"status": "blocked", "message": "该任务没有可撤销的已完成产物。"}
    source = Path(record["source"])
    output = Path(record["output"])
    try:
        validate_paths(root, source.name, output.name, question)
    except CrossOfficeError as exc:
        return {"status": "blocked", "message": str(exc)}
    if not output.is_file() or fingerprint(output)["sha256"] != record["undo_token"]:
        return {"status": "blocked", "message": "产物已变化或不存在，未删除，请人工核对。"}
    if not _same_fingerprint(record["source_fingerprint"], fingerprint(source)):
        return {"status": "blocked", "message": "原件已变化，未删除产物，请人工核对。"}
    if policy is None or not callable(confirm) or not policy.allow(
            "delete", f"确认删除本次生成的文件？\n{output}", confirm=confirm):
        return {"status": "blocked", "message": "撤销未获授权，产物与原件均保留。"}
    if not output.is_file() or fingerprint(output)["sha256"] != record["undo_token"]:
        return {"status": "blocked", "message": "确认期间产物发生变化，已停止。"}
    output.unlink()
    record["status"] = "undone"
    record["steps"].append({"step": "撤销产物", "status": "done"})
    record["updated_at"] = time.time()
    _save(directory, path.stem, record)
    return {"status": "undone", "output": output.name, "source_preserved": True}
