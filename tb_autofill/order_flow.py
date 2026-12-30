"""单张订单表的收款统计流程（V2-K）：只读本地预览、口语/按钮触发、结果卡原位显示。

不联网、不改原表。口语只在「已选定单张 xlsx + 明确问收款/卖了多少」时才拦截，
其他闲聊、审计、对账仍走原入口。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
import re
import tkinter as tk

from . import order_stats, theme, workspace_tools, tasks

_INTENT = re.compile(r"卖了多少|收款(?:多少|合计|统计|总额|金额|[？?。]*$)|收了多少钱|收了多少|进账|今天收了|订单收入|净收|营业收入"
                     r"|(?:算|统计|看看|看一下|查一下|核对一下)(?:一下)?(?:今天|今日|昨天|明天)?的?(?:订单|收款)")
_RULE_TALK = re.compile(r"配送费|运费|退款")
_RULE_WORDS = ("不算", "别算", "不要算", "不计", "去掉", "扣除", "不计算", "要算", "算上", "计入", "加上", "包含")
_EXCLUDE = (
    (re.compile(r"(?:先别算|不算|别算|去掉|扣除|不计算|不要算)(?:一下)?(?:今天的?)?(?:配送费|运费)"), "delivery"),
    (re.compile(r"(?:先别算|不算|别算|去掉|扣除|不计算|不要算)(?:一下)?(?:今天的?)?退款"), "refund"),
)


def _text(value):
    return re.sub(r"\s+", "", str(value or ""))


def is_order_intent(text):
    """明确在问订单收款（不含只靠上下文的跟话口令）。"""
    value = _text(text)
    if not value or len(value) > 80:
        return False
    if any(word in value for word in ("对账", "对不上", "底稿", "审计", "凭证", "科目", "余额", "函证", "报告", "借款")):
        return False
    return bool(_INTENT.search(value))


def is_order_request(text):
    """普通口语是否在问订单收款；只在已选单张 xlsx 时由调用方使用。"""
    value = _text(text)
    if not value or len(value) > 80:
        return False
    if any(word in value for word in ("对账", "对不上", "底稿", "审计", "凭证", "科目", "余额", "函证", "报告", "借款")):
        return False
    if is_order_intent(value):
        return True
    # 跟话（如「今天先别算配送费」）只在已经算过订单收款时才算订单口令。
    if _RULE_TALK.search(value) and any(word in value for word in _RULE_WORDS):
        return True
    return False


def exclusions(text):
    found = set()
    for pattern, key in _EXCLUDE:
        if pattern.search(_text(text)):
            found.add(key)
    return found


def after_select(app):
    """选到单张 xlsx 后只做只读预览，不计算、不上传；歧义列留给用户点选。"""
    path = getattr(app, "office_attachment", None)
    app.order_result = app.order_mapping = app.order_info = app.order_path = None
    if not path or Path(path).suffix.lower() != ".xlsx":
        return None
    app.order_before = (None, None)
    try:
        digest = tasks.fingerprint(path)
        info = order_stats.detect(path)
        info["digest"] = digest
    except Exception:
        return None
    if not getattr(app, "order_scope", None):
        app.order_day_exclude = {}
    app.order_day = None
    app.order_info = info
    app.order_choice = None
    app.order_path = Path(path)
    app.order_stale = False
    app.order_result = None
    app.order_scope = scope_from_path(path)
    if _looks_like_order(info):
        _record_started(app, Path(path), info)
    return info


def scope_from_path(path):
    """店铺范围：文件名里能唯一识别的店名（「朝阳店订单.xlsx」→ shop:朝阳店）；识别不到返回 None。"""
    import re as _re
    stem = Path(path).stem
    m = _re.match(r"^(.+?店)(?:订单|收款|流水)?$", stem)
    if not m:
        return None
    import hashlib
    folder = str(Path(path).resolve().parent).casefold()
    return "shop:" + m.group(1) + "@" + hashlib.sha256(folder.encode()).hexdigest()[:16]


def _looks_like_order(info):
    sheet = info["sheets"][0]
    roles = set(sheet["mapping"]) | set(sheet["candidates"])
    return {"date", "order", "kind", "amount", "status"} <= roles


def _record_started(app, path, info):
    """选到像订单表的文件时记下待办（只存指纹与事项，不存路径授权或整表）。"""
    from . import tasks
    store = getattr(app, "store", None)
    if not getattr(store, "path", None):
        return None
    try:
        record = tasks.start(store, goal="算一下今天的订单", path=path, day=order_stats.local_today().isoformat(),
                             day_text="今天", scope=tasks.scope_for(app, path))
    except OSError:
        return None
    app.pending_task = record
    return record


def parse_day(value):
    from datetime import date
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None


def _mapping(info, sheet_name=None):
    sheets = info["sheets"]
    sheet = next((s for s in sheets if s["name"] == sheet_name), None) if sheet_name else sheets[0]
    return sheet


def _need_choice(sheet):
    return bool(sheet["candidates"])


def _rows_text(result):
    lines = []
    for row in result["included"]:
        lines.append(f"第 {row['row']} 行 · {row['order']} · {row['kind']} · {row['amount']} · {row['status']}")
    for row in result["pending"]:
        lines.append(f"第 {row['row']} 行 · 待核：{row.get('pending') or row.get('reason')}")
    for row in result["excluded"]:
        lines.append(f"第 {row['row']} 行 · 已排除 · {row['order']} · {row['kind']} · {row['amount']}")
    if result.get("skipped"):
        for row in result["skipped"]:
            lines.append(f"第 {row['row']} 行 · 未计入（不是当天）：{row.get('order', '')} · {row.get('kind', '')} · {row.get('amount', '')}")
    return "对应行：\n" + "\n".join(lines) if lines else "没有可展示的对应行。"


def _say(app, role, text):
    """无界面（测试/后台）时跳过追加消息。"""
    if getattr(app, "agent_chat", None) is None:
        return
    from . import agent_ui
    agent_ui._append_message(app, role, text)


def _route(app, route, *, ok=True, operations=0, elapsed_ms=0, chars=0, error=False, pending=0):
    """V2-N：记一步路由（本地计算/已确认规则/需要澄清/模型协助）。无 store 时只回传不落盘。"""
    from . import routing
    store = getattr(app, "store", None)
    step = {"task": "order", "route": route, "entry": getattr(app, "routing_entry", "new"),
            "ok": ok, "error": error, "pending": pending, "operations": operations, "calls": 0,
            "elapsed_ms": elapsed_ms, "chars": chars, "usage": None}
    if getattr(store, "path", None):
        try:
            step = routing.record(store, route, task="order", entry=step["entry"], ok=ok,
                                  error=error, pending=pending, operations=operations,
                                  calls=0, elapsed_ms=elapsed_ms, chars=chars, usage=None)
        except OSError:
            pass
    log = getattr(app, "routing_steps", None)
    if log is None:
        log = []
        app.routing_steps = log
    log.append(step)
    del log[:-500]
    return step


def _valid_source(app, path, info):
    try:
        if (getattr(app, "office_attachment", None) == path
                and info is getattr(app, "order_info", None)
                and info.get("digest") == tasks.fingerprint(path)):
            return True
    except OSError:
        pass
    app.order_result = app.order_mapping = None
    _say(app, "warning", "文件或选择已变化，旧结果已失效。请重新选择订单表。")
    _route(app, "clarify", ok=None, operations=1)
    return False


def _run(app, text, mapping=None, sheet_name=None, day=None, exclude=None, instruction=None):
    """执行一次收款统计：本地计算 → 结果卡 → 待核与对应行。返回结果或 None。"""
    path = getattr(app, "order_path", None) or getattr(app, "office_attachment", None)
    if not path:
        return None
    info = getattr(app, "order_info", None) or after_select(app)
    if not info or not _valid_source(app, path, info):
        return None
    sheet = _mapping(info, sheet_name)
    if mapping is None:
        mapping = dict(sheet["mapping"])
    if _need_choice(sheet) and mapping.get("amount") not in sheet["columns"]:
        return None
    mapping.setdefault("currency", None)
    mapping = {k: v for k, v in mapping.items() if v}
    if day is None:
        day, _ = order_stats.business_day(text)
    if not day:
        return None
    import time
    started = time.monotonic()
    explicit = exclude is not None
    used_rule = False
    if exclude is None:
        from . import business_rules
        parsed = business_rules.parse(text)
        used_rule = bool(parsed)
        if parsed:
            # 文本里带了口令（且调用方没显式传排除集）时，按口令算这一次；「以后」要确认后才落盘。
            parsed, note = _apply_rules(app, text, getattr(app, "order_scope", None), day)
            if not parsed:
                return None
            if note:
                _say(app, "sys", note)
        # 显式口令优先；没有口令时 _exclude_with 会取当天的「今天不算」再回落到长期规则。
        exclude = _exclude_with(app, text, day, parsed)
        # 「这次」只影响这一问，不污染后续跟话。
        app.order_instruction = None
    previous = getattr(app, "order_result", None)
    before = previous["net"] if previous is not None else None
    before_exclude = set(getattr(app, "order_exclude", set()) or set())
    # 每次运行都记下这次实际用的排除集合，撤销/换日跟话才回到正确口径。
    app.order_exclude = set(exclude)
    app.order_day = day
    result = order_stats.compute(path, sheet["name"], mapping, day, exclude=set(exclude))
    if not _valid_source(app, path, info):
        return None
    result["exclude"] = sorted(set(exclude))
    app.order_result = result
    app.order_last_text = text
    if getattr(app, "order_stale", False):
        _say(app, "warning", "文件与上次不同，旧结论已作废，以下按当前文件重新核对。")
        app.order_stale = False
    if (before is not None and result["complete"] and previous["complete"] and before != result["net"] and set(exclude) != before_exclude
            and result["day"] == getattr(app, "order_last_day", result["day"])):
        from . import business_rules
        parts = []
        excluded_totals = result.get("excluded_totals") or {}
        for field in sorted(set(exclude) - before_exclude):
            diff = excluded_totals.get(field, Decimal("0"))
            if diff:
                parts.append(f"少算{business_rules.LABELS[field]} {_fmt(diff)}")
        if not parts:
            parts.append("已恢复计入" + "、".join(business_rules.LABELS[f] for f in sorted(before_exclude - set(exclude))))
        _say(app, "sys", f"{_fmt(before)} → {_fmt(result['net'])}，" + "，".join(parts) + "。")
    # 卡片「撤销」用：记住本次之前的排除集合与净额。
    app.order_before = (before, before_exclude)
    app.order_last_day = result["day"]
    app.order_mapping = mapping
    rows_text = _rows_text(result)
    card = _show_card(app, result, rows_text=rows_text)
    _remember(app, text, path, result, day)
    if not explicit:
        _route(app, "rule" if used_rule or exclude else "local", ok=True if result["complete"] else None, operations=1,
               elapsed_ms=int((time.monotonic() - started) * 1000), chars=len(result["summary"]),
               pending=len(result["pending"]))
    return result


def _remember(app, text, path, result, day):
    """完成后记下已验证摘要与下一步；只存必要字段，不存路径或整表。"""
    from . import tasks
    store = getattr(app, "store", None)
    if not getattr(store, "path", None):
        return
    record = dict(getattr(app, "pending_task", None) or {})
    try:
        if record.get("kind") != "order_receipt" or record.get("input_fingerprint") != app.order_info["digest"]:
            record = tasks.start(store, goal="订单收款统计", path=path, day=day.isoformat(), day_text=day.isoformat(),
                                 scope=tasks.scope_for(app, path))
        record.update(summary=result["summary"], day=day.isoformat(), day_text=day.isoformat(),
                      pending=result["pending"], state="done" if result["complete"] else "needs_check",
                      next_step="查看待核行" if result["pending"] else "可以继续问哪项最高或换个日期")
        app.pending_task = tasks.save(store, record)
    except OSError:
        pass


def _fmt(value):
    from decimal import Decimal
    text = f"{Decimal(value):,.2f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


class ReceiptCard(theme.RoundCard):
    """收款统计结果卡：复用暖白圆角卡，只展示本地算好的实收/退款/配送费/未付与摘要。"""

    def __init__(self, parent, result, *, on_copy=None, on_rows=None, on_use=None,
                 on_undo=None, on_rules=None, on_forget=None):
        super().__init__(parent, pad=16)
        self.result = result
        self.summary = order_stats.describe(result)
        body = self.body
        body.columnconfigure(0, weight=1)
        surface = theme.SURFACE
        gap = theme.px(self, 10)
        head = tk.Frame(body, bg=surface)
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        self.title_label = tk.Label(head, text="收款统计", bg=surface, fg=theme.INK, name="title",
                                    font=theme.font(11, weight="bold"))
        self.title_label.grid(row=0, column=0, sticky="w")
        self.status_pill = theme.Pill(head, "本地已核对" if result["complete"] else "部分核对 · 有待核",
                                      "ok" if result["complete"] else "warn")
        self.status_pill.grid(row=0, column=1, sticky="e")
        metrics = tk.Frame(body, bg=surface)
        metrics.grid(row=1, column=0, sticky="ew", pady=(gap, 0))
        for col in range(4):
            metrics.columnconfigure(col, weight=1, uniform="metric")
        for col, (caption, value) in enumerate((("实收", result["net"]), ("退款", result["refund"]),
                                                ("配送费", result["delivery"]), ("未付", result["unpaid"]))):
            cell = tk.Frame(metrics, bg=surface)
            cell.grid(row=0, column=col, sticky="nw")
            tk.Label(cell, text=caption, bg=surface, fg=theme.MUTED,
                     font=(theme.FAMILY["body"], 8)).pack(anchor="w")
            tk.Label(cell, text="—" if result["mixed_currency"] else _fmt(value), bg=surface, fg=theme.INK,
                     font=theme.font(15, weight="bold", family="display")).pack(anchor="w")
        text = tk.Label(body, text=self.summary, bg=surface, fg=theme.INK, justify="left", anchor="w",
                        wraplength=theme.px(self, 360), font=theme.font(10))
        text.grid(row=2, column=0, sticky="ew", pady=(gap, 0))
        note = tk.Label(body, text=result["note"], bg=surface, fg=theme.MUTED, justify="left",
                        font=theme.font(9))
        note.grid(row=3, column=0, sticky="ew", pady=(theme.px(self, 4), 0))
        bar = tk.Frame(body, bg=surface)
        bar.grid(row=4, column=0, sticky="ew", pady=(gap, 0))
        self._rows_callback = on_rows
        self.rows_button = theme.Action(bar, "查看对应行", lambda: on_rows() if callable(on_rows) else None)
        self.copy_button = theme.Action(bar, "复制摘要", self.copy)
        self.use_button = theme.Action(bar, "带入下一问", lambda: on_use(self.summary) if callable(on_use) else None)
        self.rows_button.invoke = lambda: on_rows() if callable(on_rows) else None
        self.copy_button.invoke = self.copy
        for index, widget in enumerate((self.rows_button, self.copy_button, self.use_button)):
            widget.grid(row=0, column=index, sticky="w", padx=(0 if index == 0 else 6, 0))
        bar2 = tk.Frame(body, bg=surface)
        bar2.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        self.undo_button = theme.Action(bar2, "撤销", lambda: on_undo() if callable(on_undo) else None)
        self.rules_button = theme.Action(bar2, "查看规则", lambda: on_rules() if callable(on_rules) else None)
        self.forget_button = theme.Action(bar2, "忘记", lambda: on_forget() if callable(on_forget) else None)
        self.undo_button.invoke = lambda: on_undo() if callable(on_undo) else None
        for index, widget in enumerate((self.undo_button, self.rules_button, self.forget_button)):
            widget.grid(row=0, column=index, sticky="w", padx=(0 if index == 0 else 6, 0))
        self._on_copy = on_copy

    def copy(self):
        try:
            self.clipboard_clear()
            self.clipboard_append(self.summary)
        except tk.TclError:
            pass
        if callable(self._on_copy):
            self._on_copy(self.summary)
        self._set_copy_text("已复制")
        self.after(1200, lambda: self.copy_button.winfo_exists() and self._set_copy_text("复制摘要"))

    def _set_copy_text(self, text):
        try:
            self.copy_button.itemconfigure("label", text=text)
            box = self.copy_button.bbox("label")
            if box:
                current = int(float(self.copy_button.cget("width") or 0))
                self.copy_button.configure(width=max(box[2] + 12, current))
        except (tk.TclError, AttributeError, ValueError):
            try:
                self.copy_button.configure(text=text)
            except tk.TclError:
                pass


def _base_day(app, text, day):
    """跟话时继承上一次的业务日（「那去掉配送费呢」不重复说今天）。"""
    if day is not None:
        return day
    from . import order_stats
    found, word = order_stats.business_day(text)
    if word != "今天" or "今天" in text:
        return found
    previous = getattr(app, "order_day", None)
    return previous or found


def _exclude_with(app, text, day, instruction):
    """给定指令计算要排除的类别：当前明确口令优先，否则回到长期规则（按店铺+事项）。"""
    from . import business_rules
    store = getattr(app, "store", None)
    store_path = getattr(store, "path", None)
    scope = getattr(app, "order_scope", None)
    if instruction is None:
        day_exclude = getattr(app, "order_day_exclude", None) or {}
        instruction = day_exclude.get(day)
        if instruction and instruction.get("scope") != scope:
            instruction = None  # 换店后，别家店的当天口径不沿用
    if not store_path:
        if instruction and instruction["value"] is False:
            return {instruction["field"]}
        return set()
    excluded = business_rules.effective_exclude(store_path, scope=scope, day=day, instruction=instruction)
    if instruction and instruction.get("mode") == "day":
        # 「今天不算」只限这个业务日：同一业务日后续跟话仍生效（换日即失效）。
        _set_day_instruction(app, day, instruction, scope)
    return excluded


def _set_day_instruction(app, day, instruction, scope):
    if not hasattr(app, "order_day_exclude"):
        app.order_day_exclude = {}
    day_exclude = dict(app.order_day_exclude or {})
    day_exclude[day] = {"field": instruction["field"], "mode": "day",
                        "value": instruction["value"], "scope": scope}
    app.order_day_exclude = day_exclude


def _clear_day_instruction(app, day):
    day_exclude = dict(getattr(app, "order_day_exclude", None) or {})
    if day in day_exclude:
        day_exclude.pop(day)
        app.order_day_exclude = day_exclude


def _resolve_exclude(app, text, day):
    """按文本解析一次：设置当前指令并返回要排除的类别。"""
    from . import business_rules
    instruction = business_rules.parse(text)
    app.order_instruction = instruction
    return _exclude_with(app, text, day, instruction)


def _apply_rules(app, text, scope, day):
    """解析并应用业务规则口令（V2-M）；「以后」先展示范围，确认后才保存。"""
    from . import business_rules
    from tkinter import messagebox
    store = getattr(app, "store", None)
    instruction = business_rules.parse(text)
    if not instruction:
        return None, ""
    store_path = getattr(store, "path", None)
    if not store_path:
        return instruction, ""
    path = business_rules.path_for(store)
    note = ""
    if instruction["mode"] == "always":
        if not scope:
            note = "不知道是哪家店，这条只对本次生效；要长期保存请先选店铺范围。"
            instruction = dict(instruction, mode="this")
        else:
            scope_label = scope.split(":", 1)[-1].split("@")[0]
            prompt = (f"把「{business_rules.LABELS[instruction['field']]}"
                      f"{'不算' if not instruction['value'] else '要算'}」保存为长期规则？\n"
                      f"只对「{scope_label}」在当前文件夹的同类收款统计生效，可以随时撤销、忘记；不改原表和已导出文件。")
            source, info = app.order_path, app.order_info
            if messagebox.askyesno("保存长期规则", prompt, parent=app):
                if not _valid_source(app, source, info):
                    return None, ""
                business_rules.add(path, field=instruction["field"], scope=scope, value=instruction["value"])
                note = f"已保存长期规则：{scope_label}的{business_rules.LABELS[instruction['field']]}"
                note += "不算。" if not instruction["value"] else "要算。"
            else:
                instruction = dict(instruction, mode="this")
                note = "未保存长期规则，这条只对本次生效。"
    app.order_instruction = instruction
    # 已保存的长期规则与临时口令都由 _run 交给 _exclude_with 解析；这里只返回本次口令。
    return instruction, note


def handle_message(app, text, *, mapping=None, sheet_name=None, day=None):
    """口语入口：能自动映射就直接算；有歧义先给样例点选，选完再算；缺列就说明并保留原聊天。"""
    from . import order_stats
    path = getattr(app, "office_attachment", None)
    info = getattr(app, "order_info", None) if getattr(app, "order_path", None) == path else None
    if not path:
        return None
    if info is None or getattr(app, "order_path", None) != path:
        info = after_select(app)
    if not info:
        _say(app, "warning", "无法读取订单表，请重新选择有效的 xlsx 文件。")
        _route(app, "clarify", ok=None)
        return None
    sheet = _mapping(info, sheet_name)
    day = _base_day(app, text, day)
    from . import business_rules
    if not day or (_RULE_TALK.search(text) and any(w in text for w in _RULE_WORDS) and not business_rules.parse(text)):
        _say(app, "agent", "请检查日期后再算。" if not day else "请每次指定一项费用，并说明要算还是不算。")
        _route(app, "clarify", ok=None, operations=1)
        return None
    if mapping is None and getattr(app, "order_result", None) is not None:
        mapping = getattr(app, "order_mapping", None)
    if not sheet or sheet["hidden"] or sheet["duplicates"] or (not sheet_name and len(info["sheets"]) != 1):
        _say(app, "agent", "请选用只有一张可见订单表、列名不重复的文件。")
        _route(app, "clarify", ok=None, operations=1)
        return None
    if mapping is None and _need_choice(sheet) and set(order_stats.ROLES) <= (sheet["mapping"].keys() | sheet["candidates"].keys()):
        def chosen(values):
            if getattr(app, "order_info", None) is not info or not _valid_source(app, path, info):
                return
            _run(app, text, mapping=values, sheet_name=sheet["name"], day=day)
        app.order_pick = choose_dialog(app, info, chosen)
        _route(app, "clarify", ok=None, operations=1, chars=0)
        return None
    if mapping is None:
        missing = [label for role, label in (("date", "日期"), ("order", "订单号"), ("kind", "类型"),
                                             ("amount", "金额"), ("status", "状态"))
                   if role not in sheet["mapping"]]
        if missing:
            _say(app, "agent", "这张表还缺：" + "、".join(missing) + "列，暂时算不了。"
                 "请确认表头或换一张表。")
            _route(app, "clarify", ok=None, operations=1, chars=0)
            return None
    # 本次计算统一走「当前口令优先、否则长期规则」的解析，避免临时指令在保存后丢失。
    return _run(app, text, mapping=mapping, sheet_name=sheet["name"], day=day, exclude=None,
                instruction=None)


def undo(app):
    """结果卡「撤销」：回到本次排除之前的口径（不改长期规则）。"""
    before, previous_exclude = getattr(app, "order_before", (None, None))
    if previous_exclude is None:
        return None
    day = getattr(app, "order_day", None)
    # 撤销后不再保留当天的临时口令，避免后续跟话把撤销过的排除又带回来。
    _clear_day_instruction(app, day)
    app.order_exclude = set(previous_exclude)
    app.order_instruction = None
    result = _run(app, getattr(app, "order_last_text", ""), mapping=getattr(app, "order_mapping", None),
                  day=day, exclude=set(previous_exclude), instruction=None)
    app.order_before = (before, set(previous_exclude))
    return result


def show_rules(app):
    """「查看规则」：展示当前生效的长期规则与说明。"""
    from . import business_rules
    from tkinter import messagebox
    store = getattr(app, "store", None)
    path = business_rules.path_for(store) if getattr(store, "path", None) else None
    items = [r for r in business_rules.rules(path) if r["scope"] == getattr(app, "order_scope", None)] if path else []
    lines = [business_rules.describe(item) for item in items]
    messagebox.showinfo("已保存的规则", "\n".join(lines) if lines else "还没有保存的长期规则。",
                        parent=app)


def forget(app):
    """「忘记」：清空本店长期规则（需确认）。返回是否清空。"""
    from . import business_rules
    from tkinter import messagebox
    store = getattr(app, "store", None)
    path = business_rules.path_for(store) if getattr(store, "path", None) else None
    if not path:
        return False
    if not messagebox.askyesno("忘记规则", "忘记本店已保存的长期规则？只影响以后，不改原表和已导出文件。", parent=app):
        return False
    scope = getattr(app, "order_scope", None)
    if not scope:
        return False
    for item in business_rules.rules(path):
        if item["scope"] == scope:
            business_rules.forget(path, item["id"])
    return True


def start_from_button(app):
    """「算一下今天的订单」按钮：先选单张 xlsx，再只读识别；无歧义直接算，有歧义点选。"""
    from tkinter import messagebox
    from . import agent_ui
    if app.busy or app.agent_running:
        return
    if getattr(app, "office_attachment", None) is None or getattr(app, "order_path", None) != app.office_attachment:
        path = workspace_tools.select_file(app, title="选择一张订单表（xlsx）",
                                           types=[("Excel 工作簿", "*.xlsx")])
        if not path:
            return
        agent_ui._refresh_send_preview(app, app.loaded_subject)
        after_select(app)
        app.order_exclude = set()
        app.order_instruction = None
    info = getattr(app, "order_info", None)
    if not info:
        return
    text = "算一下今天的订单"
    agent_ui._append_message(app, "me", text)
    return handle_message(app, text)


def _alive(widget):
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


def _show_card(app, result, *, rows_text=""):
    from . import agent_ui
    chat = app.agent_chat
    app.order_cards = [c for c in getattr(app, "order_cards", []) if _alive(c)]
    card_scope = getattr(app, "order_scope", None)
    card_info = getattr(app, "order_info", None)
    def current_action(action):
        if ((action is not undo or getattr(app, "order_result", None) is result)
                and getattr(app, "order_info", None) is card_info
                and getattr(app, "order_scope", None) == card_scope
                and getattr(app, "office_attachment", None) == getattr(app, "order_path", None)
                and getattr(app, "loaded_subject", None) is None):
            return action(app)
        _say(app, "sys", "这张卡片已失效，请重新选择文件后用最新结果操作。")

    card = ReceiptCard(
        chat, result,
        on_rows=lambda: agent_ui._append_message(app, "sys", rows_text or "没有可展示的对应行。"),
        on_undo=lambda: current_action(undo),
        on_rules=lambda: current_action(show_rules),
        on_forget=lambda: current_action(forget),
        on_use=lambda s: (app.agent_input.delete("1.0", "end"), app.agent_input.insert("1.0", s),
                          agent_ui._sync_send_state(app)))
    if chat is None:
        app.order_card = card
        app.order_cards.append(card)
        return card
    chat.configure(state="normal")
    chat.window_create("end", window=card, padx=theme.px(app, 34), pady=theme.px(app, 6))
    chat.insert("end", "\n", "gap")
    chat.configure(state="disabled")
    app.order_card = card
    app.order_cards.append(card)
    # Tk only knows the embedded card's final height after layout.
    chat.update_idletasks()
    agent_ui._scroll_latest(app)
    return card


def choose_dialog(app, info, on_done, *, title="确认列映射"):
    """列有歧义时的点选对话框：每类给出候选列名和样例值，由用户点选，不默认。"""
    from . import dialogs
    win = tk.Toplevel(app, bg=theme.PAPER)
    win.title(title)
    win.transient(app)
    theme.fit_window(win, 640, 420, min_width=520, min_height=360)
    sheet = info["sheets"][0]
    chosen = dict(sheet["mapping"])
    vars_ = {}
    body = tk.Frame(win, bg=theme.PAPER)
    body.pack(fill="both", expand=True, padx=18, pady=14)
    labels = {"date": "日期列", "order": "订单号列", "kind": "类型列", "amount": "金额列", "status": "状态列"}
    if "currency" in sheet["candidates"]:
        labels["currency"] = "币种列"
    preview = sheet.get("preview") or []
    header = preview[0] if preview else []
    for role, caption in labels.items():
        row = tk.Frame(body, bg=theme.PAPER)
        row.pack(fill="x", pady=4)
        tk.Label(row, text=caption, bg=theme.PAPER, fg=theme.INK, font=theme.font(10),
                 width=8, anchor="w").pack(side="left")
        if role in sheet["candidates"]:
            var = tk.StringVar(value="")
            vars_[role] = var
            for name in sheet["candidates"][role]:
                sample = ""
                if name in header:
                    index = header.index(name)
                    for line in preview[1:3]:
                        if index < len(line) and line[index] is not None:
                            sample = f"（样例：{line[index]}）"
                            break
                tk.Radiobutton(row, text=name + sample, value=name, variable=var, bg=theme.PAPER,
                               anchor="w", font=theme.font(10)).pack(side="left", padx=4)
        else:
            tk.Label(row, text=chosen.get(role, "未找到，需人工指定"), bg=theme.PAPER,
                     fg=theme.MUTED, font=theme.font(10)).pack(side="left")
    hint = tk.Label(body, text="只在本机读取，不上传原表；只有点选后才计算。", bg=theme.PAPER,
                    fg=theme.MUTED, font=theme.font(9))
    hint.pack(anchor="w", pady=(8, 4))

    def confirm():
        for role, var in vars_.items():
            if not var.get():
                hint.configure(text=f"请先选择{labels[role]}。", fg=theme.WARN)
                return
        merged = dict(chosen)
        for role, var in vars_.items():
            merged[role] = var.get()
        win.destroy()
        on_done(merged)

    bar = tk.Frame(body, bg=theme.PAPER)
    bar.pack(fill="x", pady=(8, 0))
    theme.Action(bar, "按所选列统计", confirm, primary=True).pack(side="left")
    tk.Button(bar, text="取消", command=win.destroy, relief="flat", bg=theme.PAPER,
              fg=theme.MUTED, font=theme.font(10)).pack(side="left", padx=8)
    return win
