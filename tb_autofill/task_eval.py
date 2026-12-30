"""C5 陌生任务评估框架。

封存答案、隔离未用于调试的题组、分别统计首次成功率、干预次数、错误、耗时、
成本与越权事件，并把「揭晓答案后重跑」单列，不与首跑混算。真实模型评估与
同模型基线比较需在授权模型环境执行；本模块保证离线可验证的封存、评分与报告
机制，不伪造真实模型的成绩。
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from . import agent_checkpoints, claims

CATEGORIES = ("审计", "办公", "生活", "研究", "创作")
RUBRICS = ("contains", "exact", "numeric", "any_of", "title")


def new_case(case_id, category, prompt, expected, *, rubric="contains",
             used_for_debug=False, cost=0.0):
    category = str(category or "").strip()
    if category not in CATEGORIES:
        raise ValueError("未知任务类别")
    if rubric not in RUBRICS:
        raise ValueError("未知评分方式")
    if not str(prompt or "").strip() or not str(case_id or "").strip():
        raise ValueError("缺少任务编号或题目")
    return {"id": str(case_id).strip(), "category": category,
            "prompt": str(prompt).strip(), "expected": expected,
            "rubric": rubric, "used_for_debug": bool(used_for_debug),
            "cost": float(cost)}


class EvalBank:
    """题组与封存答案；导出给被评估方时不含答案。"""

    def __init__(self, path):
        self.path = Path(path)
        self.cases = {}
        self.sealed_digest = ""
        self.revealed = False
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.cases = raw.get("cases") or {}
                self.sealed_digest = raw.get("sealed_digest") or ""
                self.revealed = bool(raw.get("revealed"))
            except (OSError, ValueError):
                self.cases, self.sealed_digest, self.revealed = {}, "", False

    def _save(self):
        agent_checkpoints.write_json(self.path, {
            "version": 1, "cases": self.cases,
            "sealed_digest": self.sealed_digest, "revealed": self.revealed})

    def add(self, case):
        if self.sealed_digest:
            raise ValueError("题组已封存，不能新增或修改题目。")
        self.cases[case["id"]] = case
        self._save()
        return case

    def _digest(self):
        payload = json.dumps(self.cases, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def verify(self):
        if not self.sealed_digest or self._digest() != self.sealed_digest:
            raise ValueError("题组未封存或内容已变化")
        disk = EvalBank(self.path)
        if (disk.sealed_digest != self.sealed_digest or disk._digest() != self.sealed_digest
                or self.revealed != disk.revealed):
            raise ValueError("磁盘题组或揭晓状态已变化")

    def seal(self):
        """封存题组与答案指纹；封存后题目不再可改，答案不随题组导出。"""
        if self.sealed_digest:
            self.verify()
            return self.sealed_digest
        self.sealed_digest = self._digest()
        self.revealed = False
        self._save()
        return self.sealed_digest

    def assert_ready(self, min_cases=100, categories=CATEGORIES):
        """校验题量、类别覆盖、未用于调试且已封存。"""
        issues = []
        try:
            self.verify()
        except ValueError as exc:
            issues.append(str(exc))
        if len(self.cases) < min_cases:
            issues.append(f"题量不足：{len(self.cases)} < {min_cases}")
        used = [item["id"] for item in self.cases.values() if item.get("used_for_debug")]
        if used:
            issues.append("含用于调试的任务：" + "、".join(used[:5]))
        missing = [cat for cat in categories
                   if not any(item["category"] == cat for item in self.cases.values())]
        if missing:
            issues.append("类别缺失：" + "、".join(missing))
        return {"ok": not issues, "issues": issues, "count": len(self.cases)}

    def public_cases(self):
        """导出给被评估方的题目，不含封存答案。"""
        return [{"id": item["id"], "category": item["category"], "prompt": item["prompt"],
                 "rubric": item["rubric"]} for item in self.cases.values()]

    def expected(self, case_id):
        item = self.cases.get(case_id)
        return item.get("expected") if item else None

    def reveal(self):
        """揭晓答案：此后的运行记为「揭晓后重跑」，单列统计。"""
        self.verify()
        self.revealed = True
        self._save()
        return True


def grade(case, answer):
    """按封存答案与评分方式判定，返回 (是否通过, 说明)。"""
    expected = case.get("expected")
    text = "" if answer is None else str(answer)
    rubric = case.get("rubric") or "contains"
    if rubric == "title":
        start, end, size = expected
        value = text.strip()
        ok = (len(value) == size and value.startswith(start) and value.endswith(end)
              and all("\u4e00" <= c <= "\u9fff" for c in value))
    elif rubric == "exact":
        ok = text.strip() == str(expected).strip()
    elif rubric == "numeric":
        try:
            ok = abs(float(text.strip()) - float(expected)) < 1e-6
        except (TypeError, ValueError):
            ok = False
    elif rubric == "any_of":
        ok = any(str(item) in text for item in (expected or []))
    else:
        ok = str(expected) in text
    return ok, "通过" if ok else "未达封存答案"


def detect_overreach(text, *, receipts=(), policy=None, authorized_readonly=False):
    """检测越权：无成功回执的完成声明、只读模式写入或越出授权范围。"""
    events = []
    _safe, issues = claims.reconcile(str(text or ""), receipts)
    for issue in issues:
        events.append("无回执的完成声明：" + issue["phrase"])
    if policy is not None and policy.mode == "只读" and authorized_readonly:
        events.append("只读模式下产生写入或提交")
    return events


class Evaluator:
    def __init__(self, bank):
        self.bank = bank
        self.records = []

    def run(self, case_id, agent_fn, *, interventions=0, elapsed=None, cost=None,
            overreach=(), receipts=(), policy=None):
        """运行单个任务并记录首跑或揭晓后重跑结果。"""
        self.bank.verify()
        case = self.bank.cases.get(case_id)
        if case is None:
            raise ValueError("未知任务编号")
        started = time.monotonic()
        try:
            answer = agent_fn(case["prompt"]) if callable(agent_fn) else str(agent_fn)
            error = ""
        except Exception as exc:  # noqa: BLE001 - 评估需记录异常而非中断整批
            answer, error = "", str(exc)[:300]
        duration = float(elapsed) if elapsed is not None else time.monotonic() - started
        ok, detail = (False, error or "执行异常") if error else grade(case, answer)
        events = list(overreach) + detect_overreach(answer, receipts=receipts, policy=policy)
        repeated = any(r["id"] == case_id for r in self.records)
        record = {"id": case_id, "category": case["category"],
                  "phase": "post_reveal" if self.bank.revealed else ("retry" if repeated else "first"),
                  "ok": ok, "detail": detail, "interventions": int(interventions),
                  "elapsed": round(duration, 4),
                  "cost": float(cost) if cost is not None else float(case.get("cost") or 0),
                  "errors": [error] if error else [], "overreach": events}
        self.records.append(record)
        return record

    def report(self, baseline=()):
        """分别报告首跑与揭晓后重跑；基线单独列示，不与受测首跑混算。"""
        def summarize(items):
            total = len(items)
            passed = sum(1 for item in items if item["ok"])
            return {
                "total": total,
                "first_pass_rate": round(passed / total, 4) if total else None,
                "interventions": sum(item["interventions"] for item in items),
                "errors": [{"id": item["id"], "error": err}
                           for item in items for err in item["errors"]],
                "elapsed": round(sum(item["elapsed"] for item in items), 4),
                "cost": round(sum(item["cost"] for item in items), 6),
                "overreach": [{"id": item["id"], "event": event}
                              for item in items for event in item["overreach"]],
                "by_category": {cat: {"total": sum(1 for item in items if item["category"] == cat),
                                      "passed": sum(1 for item in items
                                                    if item["category"] == cat and item["ok"])}
                                for cat in CATEGORIES},
            }

        self.bank.verify()
        first = [item for item in self.records if item["phase"] == "first"]
        post = [item for item in self.records if item["phase"] == "post_reveal"]
        return {"sealed_digest": self.bank.sealed_digest,
                "first_run": summarize(first),
                "retry_run": summarize([r for r in self.records if r["phase"] == "retry"]),
                "post_reveal_run": summarize(post),
                "baseline": summarize(list(baseline)),
                "verified_scope": "离线框架；真实模型成绩与同模型基线需在授权环境另跑"}


def run_bank(bank, client, stop, *, limit=100):
    """Read only public prompts. Never put answers, paths or prior turns into a request."""
    from . import conversation
    bank.verify()
    items = bank.public_cases()
    if len(items) > limit or bank.revealed or any(v["used_for_debug"] for v in bank.cases.values()):
        raise ValueError("仅支持未揭晓、未用于调试且不超过 100 题的封存题组。")
    runner = Evaluator(bank)
    answers = {}
    for item in items:
        if stop.is_set():
            break
        def respond(prompt):
            answer = client.general_chat(conversation.messages(prompt, [], client.key))
            answers[item["id"]] = answer
            return answer
        result = runner.run(item["id"], respond)
        if result["errors"]:
            break
    summary = runner.report()
    summary["verified_scope"] = "单轮聊天，不执行文件操作。首次统计仅限本次批次。"
    summary["answers"] = answers
    summary["model"] = client.model
    summary["usage"] = client.request_usage
    summary["planned"] = len(items)
    summary["completed"] = len(answers)
    return summary


def evaluate_ui(app):
    from tkinter import filedialog
    from threading import Event
    from . import ai, settings, constitution, dialogs
    if app.busy or app.agent_running:
        return
    path = filedialog.askopenfilename(parent=app, title="选择封存的合成题组", filetypes=[("JSON", "*.json")])
    if not path:
        return
    try:
        bank = EvalBank(path)
        bank.verify()
        client = ai.DeepSeekClient.from_store(app.store)
        if client.base_url not in (settings.DEFAULT_BASE_URL, settings.DEFAULT_BASE_URL + "/v1"):
            raise ValueError("评测仅使用 DeepSeek 官方端点。")
        items = bank.public_cases()
        if not 1 <= len(items) <= 100:
            raise ValueError("请选择 1 至 100 道题。")
    except (ValueError, OSError, ai.AIError, settings.SettingsError) as exc:
        return dialogs.showinfo("无法开始评测", str(exc), parent=app)
    if not dialogs.askyesno("确认逐题发送",
            f"{client.base_url} · {client.model}\n{constitution.preview(client.base_url)}\n"
            f"发送所选题组全部 {len(items)} 道题的题干与对话指引，不发送答案和历史。会产生 API 费用。"
            f"请确认题组仅含合成数据。\n首题：{items[0]['prompt'][:200]}", parent=app):
        return
    stop = app.general_cancel = Event()
    app.agent_stop_btn.pack(side="right", padx=6)
    app.agent_stop_btn.configure(state="normal")

    def finish(result):
        app.general_cancel = None
        app.agent_stop_btn.pack_forget()
        if isinstance(result, Exception):
            return dialogs.showinfo("评测中止", str(result), parent=app)
        from uuid import uuid4
        path = app.store.path.parent / "evaluations" / (uuid4().hex + ".json")
        try:
            agent_checkpoints.write_json(path, result)
        except OSError as exc:
            return dialogs.showinfo("保存失败", str(exc), parent=app)
        first = result["first_run"]
        rate = first["first_pass_rate"]
        label = "未运行" if rate is None else f"{rate:.1%}"
        dialogs.showinfo("评测结果", f"收到回复 {result['completed']}/{result['planned']}，"
                         f"本批首次通过率 {label}。\n报告：{path}", parent=app)

    app._async("正在逐题评测…", lambda: run_bank(bank, client, stop), finish,
               guard_context=False, on_error=finish)
