"""桌面界面：鼎信诺或企业 Excel → 用户模板填列与复核。

界面只负责串联与确认，所有金额仍由 matching.resolve_match 在本地计算。
"""

from __future__ import annotations

from copy import deepcopy
import queue
import sqlite3
import threading
import time
import traceback
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from . import APP_NAME, ai as ai_module
from . import dialogs as messagebox
from . import (analysis, auditlog, audit_index, brand, dxn, dxn_paper, fields, knowledge, matching,
               paper_pack, paper_sheets, papers, sampling, settings, theme, workbook,
               dxn_templates, excel_source, workspace)
from . import tb_review as review
from .tb_review import STATUS_LABEL, has_value
from .models import Subject, ledger_digest, money
from .connections import ModelDialog as AISettingsDialog

PAD = 8

FONT = theme.FAMILY["body"]
BG = theme.PAPER
CARD = theme.SURFACE
BORDER = theme.HAIRLINE
TX = theme.INK
SEC = theme.MUTED
MUTED = theme.MUTED
ACC = theme.ACCENT
ACC_SOFT = theme.ACCENT_SOFT

STATUS_TAG = {
    "matched": "ok",
    "ambiguous": "warn",
    "duplicate": "warn",
    "unmatched": "muted",
    "missing": "muted",
    "protected": "info",
    "included": "info",
    "basis_mismatch": "bad",
    "invalid": "bad",
}


def fmt_amount(value, factor=1):
    try:
        amount = money(value)
        if amount is None:
            return ""
        places = 2 + max(0, Decimal(factor).adjusted())
        return f"{amount:,.{places}f}"
    except ValueError:
        return str(value)


def paper_source_key(data):
    return (data.source_path, data.source_tables, data.source_fingerprint, data.source_missing_tables)


def request_scope(context):
    facts = context.get("facts") or {}
    scope = []
    for values, label in ((context.get("targets"), "TB 字段、匹配情况及金额"),
                          (context.get("candidates"), "账套候选科目名称、编码及路径"),
                          (facts.get("accounts"), "账套科目及金额"),
                          (facts.get("movements"), "余额变动"),
                          (facts.get("auxiliary"), "辅助核算记录"),
                          (facts.get("cutoff_samples"), "截止性样本及凭证摘要"),
                          (context.get("knowledge_refs"), "知识参考片段")):
        if values:
            scope.append(f"{label} {len(values)} 项")
    if facts.get("journal"):
        scope.append("序时账统计及凭证线索")
    if facts.get("available_sheets") or facts.get("template_reference"):
        scope.append("专项表清单及模板结构")
    document = context.get("review_document")
    if document:
        scope.append(f"{document['role']}正文：{document['name']}（{len(document['text'])} 字符）")
    return scope


class SubjectPicker(tk.Toplevel):
    """主体选择弹窗：列出完整名称与期间，支持关键字过滤，避免下拉框截断。"""

    def __init__(self, parent, labels, current=0):
        super().__init__(parent)
        self.title("选择主体")
        self.transient(parent)
        self.resizable(True, True)
        theme.fit_window(self, 760, 460, min_width=520, min_height=320)
        self.result = None
        self._labels = list(labels)

        box = tk.Frame(self, bg=CARD)
        box.pack(fill="both", expand=True, padx=14, pady=12)
        query = tk.StringVar()
        entry = ttk.Entry(box, textvariable=query)
        entry.pack(fill="x")
        entry.focus_set()

        holder = tk.Frame(box, bg=CARD)
        holder.pack(fill="both", expand=True, pady=(10, 0))
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        tree = ttk.Treeview(holder, columns=("name", "extra"), show="headings", selectmode="browse")
        tree.heading("name", text="主体名称")
        tree.heading("extra", text="年度 / 期间")
        tree.column("name", width=470, anchor="w", stretch=True)
        tree.column("extra", width=200, anchor="w")
        tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(holder, orient="vertical", command=tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=bar.set)

        def split(label):
            text = str(label)
            for mark in ("/", "｜", "|", " · "):
                if mark in text:
                    head, _, tail = text.partition(mark)
                    return head.strip(), tail.replace(mark, " ").strip()
            return text, ""

        def refresh(*_args):
            keyword = query.get().strip().lower()
            tree.delete(*tree.get_children())
            for index, label in enumerate(self._labels):
                name, extra = split(label)
                if keyword and keyword not in str(label).lower():
                    continue
                tree.insert("", "end", iid=str(index), values=(name, extra))
            children = tree.get_children()
            if children:
                tree.selection_set(children[min(current, len(children) - 1)])
                tree.focus(children[0])

        query.trace_add("write", refresh)
        refresh()

        actions = tk.Frame(self, bg=CARD)
        actions.pack(fill="x", padx=14, pady=(0, 12))

        def accept(_event=None):
            selected = tree.selection()
            if selected:
                self.result = int(selected[0])
                self.destroy()

        ttk.Button(actions, text="确定", style="Accent.TButton", command=accept).pack(side="right")
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right", padx=8)
        tree.bind("<Double-1>", accept)
        tree.bind("<Return>", accept)
        entry.bind("<Return>", lambda _event: accept())
        entry.bind("<Down>", lambda _event: (tree.focus_set(), tree.selection_set(tree.get_children()[0]) if tree.get_children() else None))
        self.grab_set()
        self.wait_window(self)


class SheetSuggestionDialog(tk.Toplevel):
    """逐条勾选模型建议；关闭窗口时不改变已有选择。"""

    def __init__(self, parent, suggestions):
        super().__init__(parent)
        self.title("选择要采纳的建议")
        self.transient(parent)
        theme.fit_window(self, 760, 480, min_width=600, min_height=360)
        self.result = None
        self.items = [(action, item) for action in ("add", "remove") for item in suggestions.get(action, [])]
        self.choices = [tk.BooleanVar(value=False) for _ in self.items]
        holder = tk.Frame(self, bg=CARD)
        holder.pack(fill="both", expand=True, padx=16, pady=12)
        canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0)
        scroll = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = tk.Frame(canvas, bg=CARD)
        window = canvas.create_window((0, 0), window=content, anchor="nw")
        content.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        for variable, (action, item) in zip(self.choices, self.items):
            text = f"{'增加' if action == 'add' else '删除'}：{item['name']}\n{item['reason']}"
            tk.Checkbutton(content, text=text, variable=variable, bg=CARD, fg=TX, anchor="w",
                           justify="left", wraplength=640, font=(FONT, 9)).pack(fill="x", pady=4)
        actions = tk.Frame(self, bg=CARD)
        actions.pack(fill="x", padx=16, pady=(0, 12))
        ttk.Button(actions, text="采纳勾选项", style="Accent.TButton", command=self._accept).pack(side="left")
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right")
        self.grab_set()

    def _accept(self):
        self.result = [(action, item) for variable, (action, item) in zip(self.choices, self.items) if variable.get()]
        self.destroy()


class VoucherPicker(tk.Toplevel):
    """由项目组复核规则初选，可排除内部往来或补选其他分录。"""

    def __init__(self, parent, journal, selected=None):
        super().__init__(parent)
        self.title("选择抽凭样本")
        self.transient(parent)
        theme.fit_window(self, 1080, 580, min_width=800, min_height=420)
        self.result = None
        rows = [row for row in journal if row.amount > 0 and not sampling.is_profit_closing(row)]
        self.default = dict(sampling.pick(rows))
        self.rows = [*self.default, *(row for row in rows if row not in self.default)]
        self.selected = set(row for row, _reason in selected) if selected is not None else set(self.default)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        note = "规则初选可调整；按凭证号、摘要或对方科目搜索，点击首列勾选。内部往来由项目组判断。"
        if not getattr(journal, "complete", True):
            note += " 样本总体不完整，请核对导入差异和读取上限。"
        note_label = tk.Label(self, text=note, bg=CARD, fg=SEC, font=(FONT, 9), anchor="w",
                              wraplength=1000, justify="left")
        note_label.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 4))
        theme.wrap_to_parent(note_label, padding=36)
        self.query = tk.StringVar()
        ttk.Entry(self, textvariable=self.query).grid(row=1, column=0, sticky="ew", padx=12, pady=4)
        holder = tk.Frame(self, bg=CARD)
        holder.grid(row=2, column=0, sticky="nsew", padx=12)
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        cols = ("chosen", "date", "voucher", "summary", "contra", "amount", "reason")
        self.tree = ttk.Treeview(holder, columns=cols, show="headings", selectmode="browse")
        for key, title, width in (("chosen", "选", 45), ("date", "日期", 100), ("voucher", "凭证号", 100),
                                  ("summary", "摘要", 260), ("contra", "对方科目", 160),
                                  ("amount", "金额", 120), ("reason", "初选理由", 200)):
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=40, anchor="e" if key == "amount" else "w")
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal = ttk.Scrollbar(holder, orient="horizontal", command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", self._space)
        self.query.trace_add("write", lambda *_args: self._refresh())
        actions = tk.Frame(self, bg=CARD)
        actions.grid(row=3, column=0, sticky="ew", padx=12, pady=12)
        self.count = tk.StringVar()
        ttk.Button(actions, text="使用所选样本", style="Accent.TButton", command=self._accept).pack(side="left")
        ttk.Button(actions, text="恢复规则初选", command=self._reset).pack(side="left", padx=8)
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right")
        tk.Label(actions, textvariable=self.count, bg=CARD, fg=SEC, font=(FONT, 9)).pack(side="left", padx=8)
        self._refresh()
        self.grab_set()

    def _refresh(self):
        query = self.query.get().strip().casefold()
        self.tree.delete(*self.tree.get_children())
        for index, row in enumerate(self.rows):
            if query and query not in " ".join((row.voucher, row.summary, row.contra, row.code)).casefold():
                continue
            self.tree.insert("", "end", iid=str(index), values=("☑" if row in self.selected else "☐",
                row.date, row.voucher, row.summary, row.contra, fmt_amount(row.amount), self.default.get(row, "")))
        self.count.set(f"已选 {len(self.selected)} 笔 / 可选 {len(self.rows)} 笔")

    def _toggle(self, iid):
        row = self.rows[int(iid)]
        if row in self.selected:
            self.selected.remove(row)
        else:
            self.selected.add(row)
        values = list(self.tree.item(iid, "values"))
        values[0] = "☑" if row in self.selected else "☐"
        self.tree.item(iid, values=values)
        self.count.set(f"已选 {len(self.selected)} 笔 / 可选 {len(self.rows)} 笔")

    def _click(self, event):
        iid = self.tree.identify_row(event.y)
        if iid and self.tree.identify_column(event.x) == "#1":
            self._toggle(iid)

    def _space(self, _event):
        selected = self.tree.selection()
        if selected:
            self._toggle(selected[0])
        return "break"

    def _reset(self):
        self.selected = set(self.default)
        self._refresh()

    def _accept(self):
        self.result = [(row, "人工选取" + ("；" + self.default[row] if row in self.default else ""))
                       for row in self.rows if row in self.selected]
        self.destroy()


class PaperDialog(tk.Toplevel):
    """生成底稿草稿：选科目与类型，模型结合本机账套事实与内置知识库起草。"""

    SCOPE_TITLE = {"paper": "生成审计底稿草稿", "notes": "生成财务报表附注草稿", "report": "生成审计报告草稿"}
    SCOPE_LABEL = {"paper": "底稿", "notes": "附注", "report": "报告"}

    def __init__(self, app, scope="paper"):
        if scope != "paper":
            raise ValueError("当前仅开放报表项目底稿草稿制作。")
        super().__init__(app)
        self.scope = scope
        self.title(self.SCOPE_TITLE.get(scope, "生成草稿"))
        self.transient(app)
        theme.fit_window(self, 900, 700, min_width=760, min_height=540)
        self.app = app
        self.store = app.store
        self.queue = queue.Queue()
        self.draft = None
        self.journal_rows, self.journal_code = None, ""
        self.paper_data = None
        self.sample_selection = None
        self.sample_source = None
        self._synced_code = ""
        self.running = False

        self.configure(bg=BG)
        heading = tk.Frame(self, bg=BG)
        heading.pack(fill="x", padx=24, pady=(20, 0))
        tk.Label(heading, text="制作底稿草稿", bg=BG, fg=TX,
                 font=(theme.FAMILY["display"], 18, "bold")).pack(anchor="w")
        shell = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=14, pady=12)
        shell.pack(fill="both", expand=True, padx=24, pady=(14, 18))
        shell.columnconfigure(1, weight=1)
        shell.rowconfigure(3, weight=1)
        self.shell = shell

        tk.Label(shell, text="报表项目", bg=CARD, fg=SEC, font=(FONT, 9)).grid(row=0, column=0, sticky="w")
        self.state = tk.StringVar(value="")
        pick = tk.Frame(shell, bg=CARD)
        pick.grid(row=0, column=1, sticky="ew", padx=8)
        self.choices = []
        self.code_var = tk.StringVar()
        self.code_box = ttk.Combobox(pick, textvariable=self.code_var, state="readonly")
        self.code_box.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.code_box.bind("<<ComboboxSelected>>", lambda _event: self._sync_paper())
        self.paper_var = tk.StringVar(value="未选择科目")
        self.current_paper = None
        self._names = {}

        tk.Label(shell, text="当前底稿", bg=CARD, fg=SEC, font=(FONT, 9)).grid(row=2, column=0, sticky="w", pady=(8, 0))
        tk.Label(shell, textvariable=self.paper_var, bg=CARD, fg=TX, font=(FONT, 9),
                 anchor="w").grid(row=2, column=1, sticky="ew", padx=8, pady=(8, 0))

        tk.Label(shell, text="底稿类型", bg=CARD, fg=SEC, font=(FONT, 9)).grid(row=1, column=0, sticky="w", pady=(8, 0))
        kind_row = tk.Frame(shell, bg=CARD)
        kind_row.grid(row=1, column=1, sticky="ew", padx=8, pady=(8, 0))
        self.with_journal = tk.BooleanVar(value=True)
        self.journal_check = ttk.Checkbutton(kind_row, text="自动读取序时账",
                                             variable=self.with_journal, state="disabled")
        self.journal_check.pack(side="left")
        self.suggest_btn = ttk.Button(kind_row, text="AI 建议专项表", command=self._suggest_sheets)
        self.suggest_btn.pack(side="left", padx=(12, 0))
        self.sample_btn = ttk.Button(kind_row, text="选择抽凭", command=self._select_samples)
        self.sample_btn.pack(side="left", padx=(8, 0))
        self.sheet_add, self.sheet_drop = [], []

        tk.Label(shell, text="包含的账套科目", bg=CARD, fg=SEC, font=(FONT, 9)).grid(row=3, column=0, sticky="nw", pady=(8, 0))
        children = tk.Frame(shell, bg=CARD)
        children.grid(row=3, column=1, sticky="nsew", padx=8, pady=(8, 0))
        children.columnconfigure(0, weight=1)
        children.rowconfigure(0, weight=1)
        self.children_tree = ttk.Treeview(children, columns=("name", "ending"), show="tree headings",
                                          selectmode="browse", height=6)
        for column, title, width in (("#0", "科目编码", 150), ("name", "报表项目科目 / 明细", 300), ("ending", "期末账面余额", 140)):
            self.children_tree.heading(column, text=title)
            self.children_tree.column(column, width=width, anchor="e" if column == "ending" else "w")
        self.children_tree.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(children, orient="vertical", command=self.children_tree.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.children_tree.configure(yscrollcommand=scroll.set)

        tk.Label(shell, text="关注点（可选）", bg=CARD, fg=SEC, font=(FONT, 9)).grid(row=4, column=0, sticky="nw", pady=(8, 0))
        focus_area = tk.Frame(shell, bg=CARD)
        focus_area.grid(row=4, column=1, sticky="ew", padx=8, pady=(8, 0))
        self.focus_text = tk.Text(focus_area, height=2, wrap="word", font=(FONT, 9), relief="flat",
                                  highlightthickness=1, highlightbackground=BORDER, padx=8, pady=6)
        self.focus_text.pack(fill="x")

        self.view = tk.Text(shell, wrap="word", font=(FONT, 9), relief="flat", state="disabled",
                            highlightthickness=1, highlightbackground=BORDER, padx=12, pady=10)
        self.view.grid(row=5, column=0, columnspan=2, sticky="nsew", pady=(10, 0))
        bar = ttk.Scrollbar(shell, orient="vertical", command=self.view.yview)
        bar.grid(row=5, column=2, sticky="ns", pady=(10, 0))
        self.view.configure(yscrollcommand=bar.set)
        self.view.grid_remove()
        bar.grid_remove()
        self.view_bar = bar

        actions = tk.Frame(shell, bg=CARD)
        actions.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.run_btn = ttk.Button(actions, text="AI 分析变动与审计说明", style="Accent.TButton", command=self._generate)
        self.run_btn.pack(side="left")
        self.export_btn = ttk.Button(actions, text="导出报表项目底稿", command=self._export,
                                     state="normal" if scope == "paper" else "disabled")
        self.export_btn.pack(side="left", padx=8)
        ttk.Button(actions, text="关闭", command=self._close).pack(side="right")
        tk.Label(shell, textvariable=self.state, bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w").grid(
            row=8, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.preview_bar = theme.RoundCard(shell, pad=12, bg=theme.SURFACE_ALT)
        self._preview_choice = None

        self._reload_choices()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def _reload_choices(self):
        """报表项目去重列示，下方展示整册包含的科目及明细。"""
        rows = self.app.rows or []
        self._source_snapshot = (self.app._context_revision, self.app.loaded_subject, ledger_digest(rows))
        self.draft, self.journal_rows, self.journal_code = None, None, ""
        self.paper_data = None
        self.sample_selection = None
        self.sample_source = None
        self.sheet_add, self.sheet_drop = [], []
        self._synced_code = ""
        self.view.configure(state="normal")
        self.view.delete("1.0", "end")
        self.view.configure(state="disabled")
        self._names = {row.code: row.name for row in rows if getattr(row, "code", "")}
        raw = papers.account_choices(rows, level=papers.PRIMARY_LEVEL, limit=None) if rows else []
        self._report_accounts = {}
        labels = {}
        for code, _label in raw:
            paper, _basis = self._resolve_paper(code)
            if paper is None and "坏账准备" in self._names.get(code, ""):
                try:
                    components = [(candidate, audit_index.reserve_components(rows, candidate,
                                    getattr(self.app, "paper_library", ())))
                                  for candidate in audit_index.resolve_papers(getattr(self.app, "paper_library", ()))]
                except ValueError:
                    components = []
                assigned = [(candidate, parts) for candidate, parts in components if parts]
                if assigned:
                    for candidate, parts in assigned:
                        labels[candidate.index_no] = candidate.label
                        self._report_accounts.setdefault(candidate.index_no, []).extend(part.code for part in parts)
                    continue
            key = paper.index_no if paper else ""
            labels[key] = paper.label if paper else "未匹配报表项目（需核对）"
            codes = self._report_accounts.setdefault(key, [])
            if code not in codes:
                codes.append(code)
        self.choices = sorted(labels.items())
        self.code_box.configure(values=[label for _key, label in self.choices])
        if self.choices:
            self.code_box.current(0)
            self._sync_paper()
            self.state.set("整册包含下方全部科目；点击明细仅查看，不会缩小出册范围。")
        else:
            self.code_var.set("")
            self.current_paper = None
            if hasattr(self, "paper_var"):
                self.paper_var.set("未选择科目")
            self.children_tree.delete(*self.children_tree.get_children())
            self.state.set("未识别到一级科目，无法归集报表项目；请先重新读取完整科目余额，二级科目不能单独出册。")

    def _resolve_paper(self, code):
        """一级科目 → 财务报表审计报表科目；标黄行在内置清单里已被排除。"""
        if self.scope != "paper" or not code:
            return None, ""
        name = self._names.get(code, "")
        return audit_index.resolve(code, name, getattr(self.app, "paper_library", ()))

    def _sync_paper(self):
        index = self.code_box.current()
        self.children_tree.delete(*self.children_tree.get_children())
        if index < 0 or index >= len(self.choices):
            self._synced_code = ""
            self.current_paper = None
            self.paper_var.set("未选择科目")
            return
        key = self.choices[index][0]
        if key != self._synced_code:
            self._synced_code = key
            self.draft, self.journal_rows, self.journal_code, self.paper_data = None, None, "", None
            self.sheet_add, self.sheet_drop = [], []
            self.sample_selection = None
            self.sample_source = None
            self.view.configure(state="normal")
            self.view.delete("1.0", "end")
            self.view.configure(state="disabled")
        self.current_paper = audit_index.find(getattr(self.app, "paper_library", ()), key) if key else None
        if self.current_paper is None:
            self.paper_var.set("未匹配报表项目，请核对科目归属后出册。")
            self.state.set("存在尚未确认归属的科目，不能静默套用底稿。")
            return
        try:
            accounts, scoped = papers.report_scope(self.app.rows, self.current_paper,
                                                   getattr(self.app, "paper_library", ()))
        except ValueError as exc:
            self.state.set(str(exc))
            return
        is_pl = self.current_paper.index_no.startswith(("4-", "5-")) or any(row.is_profit_loss for row in accounts)
        self.children_tree.heading("ending", text="本期账面发生额" if is_pl else "期末账面余额")
        for root in accounts:
            self.children_tree.insert("", "end", iid=root.code, text=root.code,
                                      values=(root.name, fmt_amount(root.period_amount if is_pl else root.ending)), open=True)
            children = [row for row in scoped if row.level == root.level + 1 and row.path.rpartition("/")[0] == root.path]
            for row in sorted(children, key=lambda item: item.code):
                self.children_tree.insert(root.code, "end", iid=row.code, text=row.code,
                                          values=(row.name, fmt_amount(row.period_amount if is_pl else row.ending)))
        self.paper_var.set(f"{self.current_paper.label}，包含 {len(accounts)} 个科目及其明细，合并出册")
        self.state.set("按报表项目整册导出；原值、备抵及净额分别列示。")

    def _confirm_request(self, request, client, code, paper_data=None):
        source = self._source_snapshot
        payload = {"purpose": "报表项目整册底稿辅助制作", **request}
        if not self._preview_request(payload, client.model, client.base_url):
            self.state.set("已取消发送，未请求模型。")
            return False
        if not self._ensure_fresh_choices() or source != self._source_snapshot or code != self._synced_code:
            self.state.set("主体、期间、TB 或科目已变化，请重新预览后发送。")
            return False
        if paper_data is not None and not self._ensure_paper_source(paper_data):
            return False
        return True

    def _preview_request(self, payload, model, destination):
        self._preview_choice = tk.StringVar(self, value="")
        body = self.preview_bar.body
        for widget in body.winfo_children():
            widget.destroy()
        context = payload.get("context") or {}
        facts = context.get("facts") or {}
        subject = facts.get("paper") or {}
        name = subject.get("name") or (facts.get("subject") if isinstance(facts.get("subject"), str) else "")
        scope = ([f"报表项目：{name}"] if name else []) + request_scope(context)
        if facts.get("focus"):
            scope.append("包含你填写的关注点")
        tk.Label(body, text=f"{payload['purpose']}  ·  {model}", bg=theme.SURFACE_ALT, fg=TX,
                 font=theme.font(10, weight="bold")).pack(anchor="w")
        details = f"发送至：{destination}\n范围：" + "；".join(scope or ["当前底稿请求"])
        tk.Label(body, text=details, bg=theme.SURFACE_ALT, fg=MUTED, justify="left",
                 wraplength=680).pack(anchor="w", pady=(4, 8))
        ttk.Button(body, text="发送并继续", style="Accent.TButton",
                   command=lambda: self._preview_choice.set("send")).pack(side="right")
        ttk.Button(body, text="取消", command=lambda: self._preview_choice.set("cancel")).pack(side="right", padx=8)
        self.preview_bar.grid(row=7, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.run_btn.configure(state="disabled")
        self.suggest_btn.configure(state="disabled")
        self.sample_btn.configure(state="disabled")
        self.export_btn.configure(state="disabled")
        self.code_box.configure(state="disabled")
        self.state.set("")
        self.wait_variable(self._preview_choice)
        confirmed = self._preview_choice.get() == "send"
        self._preview_choice = None
        self.preview_bar.grid_remove()
        self.run_btn.configure(state="normal")
        self.suggest_btn.configure(state="normal")
        self.sample_btn.configure(state="normal")
        self.export_btn.configure(state="normal")
        self.code_box.configure(state="readonly")
        return confirmed

    def _ensure_paper_source(self, data):
        try:
            if dxn.validate_paper_data_source(data):
                return True
            note = "账套来源已变化，旧草稿已失效，请重新读取并复核。"
        except OSError as exc:
            note = str(exc)
        self.paper_data, self.draft, self.sample_selection, self.sample_source = None, None, None, None
        self.state.set(note)
        return False

    def _suggest_sheets(self):
        """让模型判断该科目应增删哪些专项表，采纳前先弹窗确认。"""
        if self.scope != "paper" or self.running or self.app.busy or not self._ensure_fresh_choices():
            return
        code = self._synced_code
        if not code:
            self.state.set("请先选择科目。")
            return
        if self.store is None or not self.store.has_key or not self.store.data.get("ai_enabled"):
            messagebox.showinfo("需要接入模型", "请先在「AI 设置」中配置 API Key 并启用，再使用智能建议。",
                                parent=self)
            return
        paper = self.current_paper
        self.state.set("正在让模型判断该科目需要哪些专项表…")
        self.update_idletasks()
        try:
            if paper is None:
                raise ValueError("请先确认报表项目。")
            accounts, scoped = papers.report_scope(self.app.rows, paper, getattr(self.app, "paper_library", ()))
            data = self.paper_data or self._read_paper_data(
                self.app.loaded_subject, scoped, accounts, self.app.install_var.get().strip(), False)
            self.paper_data = data
            available = sorted((set(paper_sheets.names()) | set(dxn_templates.sheet_names(paper.name)))
                               - {"费用明细及分析表"})
            current = [spec[0] for spec in paper_sheets.for_category(
                paper_pack.category(paper.index_no, paper.name), paper_sheets.facts(data.rows, data.journal))]
            client = ai_module.DeepSeekClient.from_store(self.store)
            result = papers.suggest_sheets(
                client, name=paper.name, accounts=data.rows, available=available, journal=data.journal,
                confirm=lambda request, service: self._confirm_request(request, service, code, data),
                current_sheets=current, protected_sheets=[spec[0] for spec in paper_sheets.BASE],
                template_context=dxn_templates.planning_context(paper.name), paper_data=data)
        except Exception as exc:
            messagebox.showerror("建议失败", str(exc), parent=self)
            self.state.set("智能建议失败，可按默认专项表导出。")
            return
        lines = []
        for item in result.get("add") or []:
            lines.append(f"增加：{item['name']}　—　{item['reason']}")
        for item in result.get("remove") or []:
            lines.append(f"删除：{item['name']}　—　{item['reason']}")
        if not lines:
            if result.get("error"):
                messagebox.showerror("专项表建议失败", result["note"], parent=self)
            elif not result.get("note"):
                messagebox.showinfo("无需调整", "模型认为现有专项表已够用。", parent=self)
            self.state.set(result.get("note") or "模型未提出增删建议。")
            return
        dialog = SheetSuggestionDialog(self, result)
        self.wait_window(dialog)
        if dialog.result is None:
            self.state.set("已取消，保留原有专项表选择。")
            return
        if not self._ensure_fresh_choices() or code != self._synced_code or not self._ensure_paper_source(data):
            self.state.set("账套来源或报表项目已变化，请重新获取专项表建议。")
            return
        self.sheet_add = [item["name"] for action, item in dialog.result if action == "add"]
        self.sheet_drop = [item["name"] for action, item in dialog.result if action == "remove"]
        self.state.set(f"已采纳 {len(dialog.result)} 条专项表建议。")

    def _select_samples(self):
        if self.running or self.app.busy or not self._ensure_fresh_choices():
            return
        code, paper = self._synced_code, self.current_paper
        try:
            if not code or paper is None:
                raise ValueError("请先确认报表项目。")
            accounts, rows = papers.report_scope(self.app.rows, paper, getattr(self.app, "paper_library", ()))
            data = self.paper_data
            if data is not None and not self._ensure_paper_source(data):
                return
            if data is None or data.journal is None:
                self.state.set("正在读取序时账以选择抽凭样本…")
                self.update_idletasks()
                data = self._read_paper_data(self.app.loaded_subject, rows, accounts,
                                             self.app.install_var.get().strip(), True)
                self.paper_data = data
            if data.journal is None:
                raise ValueError("未取得序时账，无法选择抽凭样本。")
            if len(set(data.journal)) != len(data.journal):
                raise ValueError("序时账存在完全重复的分录，请先核实来源。")
        except (ValueError, OSError) as exc:
            self.state.set(str(exc))
            return
        if self.sample_selection is not None and self.sample_source != paper_source_key(data):
            self.sample_selection, self.sample_source = None, None
            self.state.set("账套来源已变化，旧抽凭选择已清除。")
        dialog = VoucherPicker(self, data.journal, self.sample_selection)
        self.wait_window(dialog)
        if dialog.result is None:
            self.state.set("已取消，保留原有抽凭选择。")
            return
        if not self._ensure_fresh_choices() or code != self._synced_code or not self._ensure_paper_source(data):
            self.state.set("账套来源或报表项目已变化，请重新选择抽凭。")
            return
        self.sample_selection = tuple(dialog.result)
        self.sample_source = paper_source_key(data)
        self.state.set(f"已选择 {len(self.sample_selection)} 笔抽凭样本；导出后请复核。")

    @staticmethod
    def _read_paper_data(subject, rows, accounts, install_path, want_journal):
        if subject is None:
            raise ValueError("请先读取科目余额，确定主体、期间及账套后再制作底稿。")
        data = dxn.read_paper_data(subject, tuple(row.code for row in accounts), install_path,
                                   with_journal=want_journal)
        keys = ("code", "name", "path", "direction", "opening", "ending", "debit", "credit", "level",
                "subject_id", "year", "month", "basis", "ledger_id")
        expected = sorted(tuple(getattr(row, key) for key in keys) for row in rows)
        actual = sorted(tuple(getattr(row, key) for key in keys) for row in data.rows)
        if expected != actual:
            raise ValueError("账套来源与当前已复核科目余额不一致，请重新读取并复核。")
        return data

    def _close(self):
        if self._preview_choice is not None:
            self._preview_choice.set("cancel")
            return
        if self.running:
            messagebox.showinfo("任务进行中", "请等待当前底稿任务结束后关闭，以确保临时副本正确清理。", parent=self)
            return
        self.running = False
        self.destroy()

    def _ensure_fresh_choices(self):
        """账套科目在对话框打开后发生变化时，先刷新候选，避免拿到别的账套的科目。"""
        current = (self.app._context_revision, self.app.loaded_subject, ledger_digest(self.app.rows or []))
        if current != getattr(self, "_source_snapshot", None):
            self._reload_choices()
            self.state.set("科目余额已更新，已刷新科目列表，请重新确认科目后再生成。")
            return False
        return True

    def _generate(self):
        if self.running or self.app.busy:
            return
        if not self._ensure_fresh_choices():
            return
        if not self.app.rows:
            self.state.set("请先在「对话」读取科目余额。")
            return
        code = self._synced_code
        if not code:
            self.state.set("请选择科目。")
            return
        try:
            if self.current_paper is None:
                raise ValueError("未匹配报表项目，请先核对科目归属。")
            accounts, rows = papers.report_scope(self.app.rows, self.current_paper,
                                                  getattr(self.app, "paper_library", ()))
            if self.app.store is None or not self.app.store.data.get("ai_enabled"):
                raise ValueError("AI 未启用，可直接导出本地底稿；填写模型文字需先启用 AI。")
            client = ai_module.DeepSeekClient.from_store(self.app.store)
        except (ValueError, ai_module.AIError, settings.SettingsError) as exc:
            self.state.set(str(exc))
            return
        focus = self.focus_text.get("1.0", "end").strip()
        want_journal = self.scope == "paper"
        paper, subject = self.current_paper, self.app.loaded_subject
        subject_label, install_path = self.app._subject_label(), self.app.install_var.get().strip()
        self.running = True
        self.app._set_busy(True, "正在准备底稿预览…")
        self.run_btn.configure(state="disabled")
        self.state.set("正在读取序时账并生成草稿…" if want_journal else "正在生成草稿（模型 + 内置知识库）…")

        def work():
            try:
                data = self._read_paper_data(subject, rows, accounts, install_path, want_journal)
                if data.journal is None:
                    raise ValueError("未取得序时账，无法结合凭证生成审计说明；请检查账套来源后重试。")
                texts = [item.text for item in paper_pack.procedures(paper.index_no, paper.name)]
                request = papers.pack_request(rows=data.rows, paper=paper, procedures=texts,
                                              subject_label=subject_label, focus=focus, journal=data.journal,
                                              library=getattr(self.app, "paper_library", ()), paper_data=data)
                self.queue.put(("preview", (request, data, code, client)))
            except Exception as exc:  # 网络、校验、知识库异常都回到界面
                self.queue.put(("error", str(exc)))

        threading.Thread(target=work, daemon=True).start()
        self.after(150, self._poll)

    def _poll(self):
        if not self.running:
            return
        try:
            status, value = self.queue.get_nowait()
        except queue.Empty:
            self.after(150, self._poll)
            return
        self.running = False
        self.app._set_busy(False)
        self.run_btn.configure(state="normal")
        if not self._ensure_fresh_choices():
            return
        if status == "error":
            self.state.set("生成失败：" + value)
            return
        if status == "preview":
            request, data, code, client = value
            if not self._confirm_request(request, client, code, data):
                return
            self.running = True
            self.app._set_busy(True, "正在填写底稿文字…")
            self.run_btn.configure(state="disabled")
            self.state.set("正在填写文字草稿…")

            def send():
                try:
                    answer = client.paper_text(request)
                    self.queue.put(("ok", (papers.pack_result(answer, request), data, code)))
                except papers.UnverifiedNarrativeError as exc:
                    self.queue.put(("unverified", (str(exc), data, code)))
                except Exception as exc:
                    self.queue.put(("error", str(exc)))

            threading.Thread(target=send, daemon=True).start()
            self.after(150, self._poll)
            return
        if status == "unverified":
            detail, data, code = value
            if code != self._synced_code or not self._ensure_paper_source(data):
                self.state.set("账套来源或报表项目已变化，请重新读取后复核。")
                return
            previous = self.draft is not None and self.paper_data is not None and (
                paper_source_key(self.paper_data) == paper_source_key(data))
            self.paper_data = data
            self.journal_rows, self.journal_code = data.journal, code
            if not previous:
                self.draft = {"kind": "local"}
            result = "此前草稿已保留" if previous else "已准备本地事实草稿，可直接导出"
            self.state.set(f"AI 文字未采纳；{result}。")
            messagebox.showwarning("AI 内容待核实", f"{detail}\n\nAI 文字未写入底稿；{result}。"
                                   "本地账套数字仍可用于导出，原因及审计结论请人工复核。", parent=self)
            return
        value, data, code = value
        if self.scope == "paper" and code != self._synced_code:
            self.state.set("所选科目已变化，已丢弃旧任务结果。")
            return
        self.paper_data = data
        self.journal_rows, self.journal_code = data.journal if data else None, code
        self.draft = value
        self.draft["generated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.view.configure(state="normal")
        self.view.delete("1.0", "end")
        if value.get("kind") == "pack":
            texts = [item.text for item in paper_pack.procedures(
                self.current_paper.index_no if self.current_paper else "",
                self.current_paper.name if self.current_paper else "")]
            self.view.insert("1.0", papers.pack_preview(value, texts))
        else:
            self.view.insert("1.0", value["body"])
        if value.get("refs"):
            self.view.insert("end", "\n\n依据内置知识库：\n")
            for item in value["refs"]:
                self.view.insert("end", f"[{item['citation_id']}] {item['title']}\n")
        self.view.configure(state="disabled")
        self.export_btn.configure(state="normal")
        journal = value.get("journal") or {}
        validation_warnings = value.get("validation_warnings") or []
        if validation_warnings:
            self.state.set(f"AI 说明已生成；{len(validation_warnings)} 处内容待核实，已在底稿标注。")
            details = "\n".join(validation_warnings[:8])
            if len(validation_warnings) > 8:
                details += f"\n另有 {len(validation_warnings) - 8} 处，详见底稿复核自检清单。"
            messagebox.showwarning("部分 AI 内容待核实", "已保留可核对的文字，下列内容未采纳：\n\n" + details +
                                   "\n\n请结合账套和审计证据复核全部说明。", parent=self)
        elif value.get("analysis_missing") or not value.get("analysis_notes"):
            self.state.set(f"已收到 AI 说明，仍有 {len(value.get('analysis_missing') or [])} 项变动分析待补，请重试或核实后导出。")
        elif value.get("has_journal"):
            self.state.set(f"草稿已生成，含序时账 {journal.get('count', 0)} 笔；请复核后使用。")
        else:
            self.state.set("草稿已生成；请复核后使用，金额未由模型改写。")

    def _export(self):
        if not self._ensure_fresh_choices():
            return
        if self.running or self.app.busy:
            self.state.set("请等待当前任务结束后再导出。")
            return
        if self.scope == "paper":
            if self.app.store is not None and self.app.store.data.get("ai_enabled") and not self.draft:
                if messagebox.askyesno("尚未生成 AI 分析", "是否先生成变动分析和审计说明？\n选择“否”仅导出本地数值与待分析提示。",
                                       parent=self):
                    self._generate()
                    return
            self._export_pack()
            return
        if not self.draft:
            return
        paper = self.draft.get("paper") or {}
        tag = self.SCOPE_LABEL.get(self.scope, "草稿")
        prefix = paper.get("index_no") or ""
        name = f"{prefix + '-' if prefix else ''}{tag}底稿-{self.draft['subject']['code']}-{self.draft['kind_label']}.xlsx"
        path = filedialog.asksaveasfilename(title="导出 Excel 底稿（草稿，需复核）", defaultextension=".xlsx",
                                            filetypes=[("Excel 工作簿", "*.xlsx")], initialfile=name)
        if not path:
            return
        try:
            output = papers.export_xlsx(path, self.draft, subject_label=self.app._subject_label(),
                                        prepared_by=self.app.prepared_by,
                                        reviewed_by=self.app.reviewed_by,
                                        export_time=datetime.now().strftime("%Y-%m-%d %H:%M"))
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法导出", str(exc), parent=self)
            return
        self.app._audit("draft_paper", output=str(output), code=self.draft["subject"]["code"],
                        kind=self.draft["kind"], reviewed=False,
                        prepared_by=self.app.prepared_by, reviewed_by=self.app.reviewed_by)
        self.state.set(f"已导出 Excel 底稿：{output}")

    def _export_pack(self):
        """导出整册底稿：目录、审定表、明细表、程序表、抽凭表、专项表、披露表、复核清单。"""
        if not self._ensure_fresh_choices():
            return
        code = self._synced_code
        if not code:
            self.state.set("请选择科目后再导出。")
            return
        paper = self.current_paper
        try:
            if paper is None:
                raise ValueError("未匹配报表项目，请先核对科目归属。")
            accounts, scoped_rows = papers.report_scope(self.app.rows, paper, getattr(self.app, "paper_library", ()))
            data = self.paper_data
            if data is not None and not self._ensure_paper_source(data):
                return
            if data is None or data.journal is None:
                self.state.set("正在从一致副本准备整册科目、客商及月度发生额…")
                self.update_idletasks()
                data = self._read_paper_data(self.app.loaded_subject, scoped_rows, accounts,
                                              self.app.install_var.get().strip(), True)
                self.paper_data = data
        except (ValueError, OSError) as exc:
            self.state.set(str(exc))
            return
        prefix = paper.index_no if paper else ""
        name = f"{prefix} {paper.name}-底稿.xlsx"
        from . import evidence_ui
        try:
            project = evidence_ui.current_store(self.app)
            initial = project.root / "底稿" if project else None
            if initial is not None:
                initial.mkdir(exist_ok=True)
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror("无法读取项目资料",
                                 f"未导出底稿。请在「项目资料」检查目录和数据库后重试。\n{exc}", parent=self)
            return
        path = filedialog.asksaveasfilename(title="导出整册 Excel 底稿（草稿，需复核）", defaultextension=".xlsx",
                                            filetypes=[("Excel 工作簿", "*.xlsx")], initialfile=name, initialdir=initial)
        if not path:
            return
        if not self._ensure_fresh_choices() or code != self._synced_code:
            self.paper_data, self.draft = None, None
            self.state.set("来源或科目已变化，请重新确认后导出。")
            return
        if not self._ensure_paper_source(data):
            return
        journal = data.journal
        selected = self.sample_selection
        if selected is not None and (self.sample_source != paper_source_key(data) or journal is None or
                                     any(row not in journal for row, _reason in selected)):
            self.sample_selection, self.sample_source = None, None
            self.state.set("序时账与所选样本不一致，请重新选择抽凭。")
            return
        sampler = (lambda _name, _journal: (list(selected), "人工选择")) if selected is not None else None
        self.journal_rows, self.journal_code = journal, code
        narrative = self.draft if self.draft and self.draft.get("kind") == "pack" else {}
        try:
            evidence_rows = evidence_ui.paper_rows(self.app, prefix)
        except (OSError, sqlite3.Error, ValueError) as exc:
            messagebox.showerror("无法读取项目资料",
                                 f"未导出底稿。请在「项目资料」检查目录和数据库后重试。\n{exc}", parent=self)
            return
        try:
            template = self.app.template_var.get().strip()
            if template and Path(template).resolve() == Path(path).resolve():
                raise ValueError("请为底稿选择新文件，保留原 TB 模板。")
            output = dxn_paper.build(
                path, paper=paper, subject_label=self.app._subject_label(),
                rows=data.rows, resolve=lambda code, name: audit_index.resolve(
                    code, name, getattr(self.app, "paper_library", ()))[0],
                prepared_by=self.app.prepared_by, reviewed_by=self.app.reviewed_by,
                when=datetime.now().strftime("%Y-%m-%d"),
                procedures=paper_pack.procedures(prefix, paper.name if paper else ""),
                narrative=narrative, journal=journal, paper_data=data,
                sheet_add=self.sheet_add, sheet_drop=self.sheet_drop, sampler=sampler,
                evidence_rows=evidence_rows)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法导出", str(exc), parent=self)
            return
        self.app._audit("draft_paper_pack", output=str(output), code=code,
                        index_no=prefix, kind="pack", reviewed=False, has_narrative=bool(narrative),
                        prepared_by=self.app.prepared_by, reviewed_by=self.app.reviewed_by)
        self.state.set(f"已导出整册底稿（{'含' if narrative else '未含'}模型文字）：{output}")


class HoverTip:
    """控件悬浮提示：长主体名、长路径被控件宽度截断时，仍能看到完整内容。"""

    def __init__(self, widget, variable):
        self.widget, self.variable = widget, variable
        self.window = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")

    def _show(self, _event=None):
        text = str(self.variable.get() or "").strip()
        if not text or self.window is not None:
            return
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        window = tk.Toplevel(self.widget)
        window.wm_overrideredirect(True)
        window.wm_geometry(f"+{x}+{y}")
        tk.Label(window, text=text, bg=theme.INK, fg=theme.PAPER,
                 font=(theme.FAMILY["body"], 9), padx=9, pady=5, justify="left",
                 wraplength=520).pack()
        self.window = window

    def _hide(self, _event=None):
        if self.window is not None:
            self.window.destroy()
            self.window = None


def _startup_art(root):
    """Show the approved landscape on the same Tk interpreter as the main window."""
    from PIL import Image, ImageTk
    width, height = theme.work_area(root)
    with Image.open(brand.SPLASH) as art:
        art.thumbnail((min(theme.px(root, 740), int(width * .86)), int(height * .76)), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(art, master=root)
    root.withdraw()
    panel = tk.Toplevel(root)
    panel.overrideredirect(True)
    panel.geometry(f"+{(width-photo.width())//2}+{(height-photo.height())//2}")
    panel.art = photo
    tk.Label(panel, image=photo, bd=0, highlightthickness=0).pack()
    panel.update_idletasks()
    return panel


def _reveal(root, panel):
    if panel.winfo_exists():
        root.deiconify()
        panel.destroy()


class App(tk.Tk):
    def __init__(self, *, splash=False):
        super().__init__()
        panel = None
        if splash:
            try:
                panel = _startup_art(self)
            except (ImportError, OSError, tk.TclError):
                self.deiconify()
        self.title(brand.WINDOW_TITLE)
        self.brand_small = tk.PhotoImage(master=self, file=str(brand.icon(32)))
        self.brand_mark = tk.PhotoImage(master=self, file=str(brand.icon(48)))
        self.brand_icon = tk.PhotoImage(master=self, file=str(brand.icon(256)))
        self.iconphoto(True, self.brand_icon, self.brand_small)
        # 适配不同分辨率与缩放：以「可用工作区」为上界，留出标题栏与任务栏，
        # 底部操作区不再被裁掉；150% 缩放下也按 DPI 折算最小尺寸。
        area_w, area_h = theme.work_area(self)
        width = min(theme.px(self, 1480), area_w - theme.px(self, 24))
        height = min(theme.px(self, 920), area_h - theme.px(self, 24))
        width, height = max(theme.px(self, 720), width), max(theme.px(self, 520), height)
        left = max(0, (area_w - width) // 2)
        top = max(0, (area_h - height) // 2)
        self.geometry(f"{width}x{height}+{left}+{top}")
        # minsize 不能超过工作区，否则小屏上窗口无法缩到可见范围。
        self.minsize(min(theme.px(self, 1000), width), min(theme.px(self, 620), height))
        self.queue = queue.Queue()
        self.busy = False
        self.projects = []
        self.subjects = []
        self.rows = []
        self.results = []
        self.scan = None
        self.current_subject = None
        self.loaded_subject = None
        self._context_revision = 0
        self.ai_state = tk.StringVar(value="未配置")
        self.library = knowledge.LocalLibrary()
        self.knowledge_refs = []
        self.review_document = None
        self.agent_running = False
        self.agent_runtime = None
        self.agent_result = None
        self.agent_context = None
        self.agent_events = []
        try:
            self.audit = auditlog.AuditLog()
        except Exception:
            self.audit = None
        self._load_settings()
        self.prepared_by_var = tk.StringVar(value=(self.store.data.get("prepared_by", "") if self.store else ""))
        self.reviewed_by_var = tk.StringVar(value=(self.store.data.get("reviewed_by", "") if self.store else ""))
        # 底稿索引清单：缺失时映射为空，界面按“无对应报表科目”处理，不猜索引号。
        self.paper_library = audit_index.bundled()
        self._init_style()
        self._build()
        self.bind("<Map>", lambda event: theme.style_window_caption(self) if event.widget is self else None)
        self._bind_context_changes()
        self.protocol("WM_DELETE_WINDOW", self._request_close)
        self.after(80, self._pump)
        self._sync_ai_state()
        self.bind("<Map>", self._enable_drop, add="+")
        if panel is not None:
            panel.bind("<Button-1>", lambda _: _reveal(self, panel))
            panel.bind("<Escape>", lambda _: _reveal(self, panel))
            self.after(1250, _reveal, self, panel)

    def _enable_drop(self, event):
        if event.widget is self and not hasattr(self, "_drop_proc"):
            from . import file_drop, ledger_chat
            if file_drop.install(self, lambda paths: ledger_chat.drop(self, paths)):
                self.agent_input_hint.configure(text="发消息，或拖入文件…")

    # ---------- 基础设施 ----------

    def _bind_context_changes(self):
        for name in ("install_var", "project_var", "subject_var", "year_var", "month_var",
                     "template_var", "period_var", "unit_var"):
            ledger = name in {"install_var", "project_var", "subject_var", "year_var", "month_var"}
            subject = name in {"install_var", "project_var"}
            getattr(self, name).trace_add("write", lambda *_args, ledger=ledger, subject=subject:
                                       self._invalidate_review(clear_ledger=ledger, clear_subject=subject))

    def _invalidate_review(self, *, clear_ledger=False, clear_subject=False):
        self._context_revision += 1
        self.scan, self.results = None, []
        self._chat_clear()
        self.scan_state.set("来源或设置已变化，请在审计对话中重新复核 TB")
        if clear_ledger:
            self.rows, self.loaded_subject = [], None
            self.knowledge_refs, self.review_document = [], None
            self.ledger_state.set("请重新读取科目余额")
        if clear_subject:
            self.current_subject, self.subjects = None, []
            self.subject_box.configure(values=())
            self.subject_var.set("")
        self._refresh_tree()

    def _request_close(self):
        if getattr(self, "agent_running", False):
            if messagebox.askyesno("审计 Agent 运行中", "Agent 仍在运行。是否停止，并在本轮本地写入结束后自动退出？\n"
                                                        "当前本地写入完成前不会强制中断。", parent=self):
                self._close_after_agent = True
                self.status_var.set("正在停止 Agent，结束后自动退出…")
                from . import agent_ui
                agent_ui.stop(self)
            return
        if self.busy or getattr(getattr(self, 'intake', None), 'running', False):
            messagebox.showinfo("任务进行中", "请等待当前任务完成后退出，以确保临时副本和输出文件正确关闭。", parent=self)
            return
        self._save_signers()
        self.destroy()

    def _load_settings(self):
        try:
            self.store = settings.SettingsStore()
        except settings.SettingsError as exc:
            self.store = None
            self._pending_error = str(exc)
        else:
            self._pending_error = ""

    def _init_style(self):
        """样式集中在 theme 中维护：纸面底色、发丝边框、单一深青强调色。"""
        theme.install(self)
        style = ttk.Style(self)
        style.configure("Card.TFrame", background=CARD)
        style.configure("Card.TLabel", background=CARD, foreground=SEC)

    def _build(self):
        self.chat_visible = False
        workspace.build_shell(self)
        self._build_header()
        self.template_var = tk.StringVar()
        self.period_var = tk.StringVar(value="both")
        self.unit_var = tk.StringVar(value="自动")
        self._build_tb_review()
        self._build_log()
        workspace.build_pages(self)
        self._build_chat()
        workspace.navigate(self, "agent")
        if self._pending_error:
            self._log("设置读取失败：" + self._pending_error, error=True)

    def _card(self, row, title, pady=(10, 0), parent=None, column=0, padx=32):
        """白底卡片：1px 边框 + 标题，替代有年代感的 LabelFrame。"""
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER,
                         highlightthickness=1, bd=0)
        outer.grid(row=row, column=column, sticky="nsew", padx=padx, pady=pady)
        head = tk.Frame(outer, bg=CARD)
        head.pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(head, text=title, bg=CARD, fg=TX,
                 font=theme.font(11, weight="bold", family="display")).pack(side="left")
        body = tk.Frame(outer, bg=CARD)
        body.pack(fill="both", expand=True, padx=16, pady=(8, 12))
        return outer, body, head

    def _fit_popdown(self, box, values):
        """下拉弹层按最长条目加宽：ttk 默认与控件同宽，长主体名会被截断。

        中文按两倍字宽估算，宽度上限 120 字符，避免弹层超出屏幕。
        """
        widest = max((len(str(value)) for value in values), default=0)
        if not widest:
            return
        width = min(120, max(28, widest * 2 + 4))
        try:
            popdown = self.tk.call("ttk::combobox::PopdownWindow", box)
            self.tk.call(f"{popdown}.f.l", "configure", "-width", width)
        except tk.TclError:
            return

    def _build_header(self):
        bar = tk.Frame(self.content, bg=BG)
        self.page_header = bar
        bar.grid(row=0, column=0, sticky="ew")
        inner = tk.Frame(bar, bg=BG)
        self.header_inner = inner
        inner.pack(fill="x", padx=32, pady=(26, 14))
        inner.columnconfigure(0, weight=1)
        tk.Label(inner, textvariable=self.page_title, bg=BG, fg=TX,
                 font=theme.font(23, family="display"), anchor="w").grid(
            row=0, column=0, sticky="w")
        context = tk.Label(inner, textvariable=self.page_context, bg=BG, fg=MUTED,
                           font=theme.font(11), anchor="w", justify="left", width=1)
        context.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        context.bind("<Configure>", lambda event: context.configure(wraplength=event.width))
        self.page_subtitle = context
        self.page_stats = tk.Label(inner, textvariable=self.header_stats, bg=BG, fg=SEC,
                                   font=theme.font(11), anchor="e")
        self.page_stats.grid(row=0, column=1, rowspan=2, sticky="e")
        theme.Action(inner, "", self.toggle_sidebar, icon="panel", quiet=True).grid(
            row=0, column=2, padx=(12, 0), sticky="e")

    def _build_source(self, parent):
        self.home_source, body, head = self._card(2, "账套来源", parent=parent, padx=0, pady=(8, 0))
        self.home_source.grid_remove()
        tk.Label(head, text="鼎信诺", bg=CARD, fg=SEC, font=theme.font(9)).pack(side="right")
        body.columnconfigure(1, weight=1)

        ttk.Label(body, text="安装目录", style="Card.TLabel").grid(row=0, column=0, sticky="w")
        self.install_var = tk.StringVar()
        install = ttk.Entry(body, textvariable=self.install_var, width=1)
        install.grid(row=0, column=1, sticky="ew", padx=12)
        self.install_entry = install
        HoverTip(install, self.install_var)
        ttk.Button(body, text="自动探测", command=self._autodetect).grid(row=0, column=2, sticky="ew")
        ttk.Button(body, text="浏览…", command=self._choose_install).grid(row=0, column=3, padx=(8, 0))

        ttk.Label(body, text="项目", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.project_var = tk.StringVar()
        self.project_box = ttk.Combobox(body, textvariable=self.project_var, state="readonly", width=1)
        self.project_box.grid(row=1, column=1, sticky="ew", padx=12, pady=(8, 0))
        self.project_box.bind("<<ComboboxSelected>>", lambda _event: self._load_subjects())
        self.project_full = tk.StringVar()
        HoverTip(self.project_box, self.project_full)
        ttk.Button(body, text="扫描项目", command=self._scan_projects).grid(row=1, column=2, sticky="ew", pady=(8, 0))

        # 主体 / 期间分两行排布：一行塞满 8 个控件时，150% 缩放下「截止月」
        # 与「读取科目余额」会被卡片裁掉。
        ttk.Label(body, text="主体单位", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.subject_var = tk.StringVar()
        self.subject_box = ttk.Combobox(body, textvariable=self.subject_var, state="readonly", width=1)
        self.subject_box.grid(row=2, column=1, sticky="ew", padx=12, pady=(8, 0))
        self.subject_box.bind("<<ComboboxSelected>>", self._on_subject)
        self.subject_full = tk.StringVar()
        HoverTip(self.subject_box, self.subject_full)
        ttk.Button(body, text="检索主体", command=self._pick_subject).grid(row=2, column=2, sticky="ew", pady=(8, 0))

        period = tk.Frame(body, bg=CARD)
        period.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(12, 0))
        ttk.Label(period, text="年度", style="Card.TLabel").pack(side="left")
        self.year_var = tk.StringVar()
        ttk.Combobox(period, textvariable=self.year_var, width=6,
                     values=[str(year) for year in range(2000, 2101)]).pack(side="left", padx=(8, 12))
        ttk.Label(period, text="截止月", style="Card.TLabel").pack(side="left")
        self.month_var = tk.StringVar()
        ttk.Combobox(period, textvariable=self.month_var, width=4,
                     values=[str(month) for month in range(1, 13)]).pack(side="left", padx=8)
        tk.Frame(body, bg=BORDER, height=1).grid(row=4, column=0, columnspan=4, sticky="ew", pady=(16, 10))
        footer = tk.Frame(body, bg=CARD)
        footer.grid(row=5, column=0, columnspan=4, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.ledger_state = tk.StringVar()
        self.status_var = tk.StringVar(value="原账套只读")
        status = tk.Label(footer, textvariable=self.status_var, bg=CARD, fg=MUTED, width=1,
                          font=theme.font(9), anchor="w", justify="left")
        status.grid(row=0, column=0, sticky="ew", padx=(0, 10), pady=(0, 3))
        status.bind("<Configure>", lambda event: status.configure(wraplength=max(1, event.width)), add="+")
        # 来源加载失败时就地提示：运行日志在另一页，收起状态下用户看不到。
        self.source_hint_var = tk.StringVar()
        self.source_hint = tk.Label(footer, textvariable=self.source_hint_var, bg=CARD, fg=theme.BAD,
                                    font=theme.font(9), anchor="w", justify="left", width=1)
        self.source_hint.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.source_hint.bind("<Configure>",
                              lambda event: self.source_hint.configure(wraplength=max(1, event.width)),
                              add="+")
        self.source_hint.grid_remove()
        self.home_read = ttk.Button(footer, text="读取科目余额", style="Accent.TButton", command=self._read_ledger)
        self.home_read.grid(row=0, column=1, sticky="e")
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=theme.px(self, 120))

    def _build_tb_review(self):
        window = tk.Toplevel(self)
        window.withdraw()
        self.tb_review = window
        window.title(f"{APP_NAME} · TB 核对明细")
        window.configure(bg=BG)
        window.transient(self)
        window.protocol("WM_DELETE_WINDOW", window.withdraw)
        window.bind("<Escape>", lambda _event: window.withdraw())
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        outer, body, _head = self._card(0, "TB 核对明细", parent=window, padx=18, pady=18)
        outer.grid_configure(sticky="nsew")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(1, weight=1)

        bar = tk.Frame(body, bg=CARD)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        action = tk.Frame(bar, bg=CARD)
        action.pack(fill="x", pady=(0, 10))
        self.tb_review_summary = action
        ttk.Button(action, text="另存已选字段", style="Accent.TButton",
                   command=self._write_excel).pack(side="right")
        self.scan_state = tk.StringVar(value="")
        tk.Label(action, textvariable=self.scan_state, bg=CARD, fg=MUTED,
                 font=theme.font(8)).pack(side="left", padx=4)
        self.period_state = tk.StringVar(value="")
        self.period_notice = tk.Label(bar, textvariable=self.period_state, bg=theme.WARN_SOFT, fg=theme.WARN,
                                      font=theme.font(8), anchor="w", justify="left", padx=8, pady=4)
        self.period_notice.bind("<Configure>", lambda event: self.period_notice.configure(
            wraplength=max(event.width - 16, 1)))
        controls = tk.Frame(bar, bg=CARD)
        controls.pack(fill="x")
        self.filter_var = tk.StringVar(value="全部")
        chooser = ttk.Combobox(controls, textvariable=self.filter_var, state="readonly", width=9,
                               values=("全部", "需我处理", "已有差异", "可写入", "已选中", *STATUS_LABEL.values()))
        chooser.pack(side="left")
        chooser.bind("<<ComboboxSelected>>", lambda _event: self._refresh_tree())
        self.review_query = tk.StringVar()
        search = ttk.Entry(controls, textvariable=self.review_query, width=14)
        search.pack(side="left", padx=(6, 0), fill="x", expand=True)
        search.bind("<Escape>", lambda _: self.review_query.set("") or "break")
        window.bind("<Control-f>", lambda _: search.focus_set())
        self.review_query.trace_add("write", self._schedule_review_search)
        for text, command in (("勾选当前空白项", self._select_all_fillable), ("指定来源", self._manual_source)):
            ttk.Button(controls, text=text, command=command).pack(side="left", padx=(6, 0))
        # 低频动作收进「更多」，工具栏只留最常用的两个。
        more = ttk.Menubutton(controls, text="更多")
        menu = tk.Menu(more, tearoff=False, bg=CARD, fg=TX, activebackground=theme.ACCENT_SOFT,
                       activeforeground=TX, bd=0, font=(FONT, 9))
        for text, command in (("允许覆盖", self._allow_overwrite), ("取消当前列表勾选", self._clear_selection),
                              ("变动分析", self._analyze_movements), ("导出复核清单", self._export_report)):
            menu.add_command(label=text, command=command)
        more.configure(menu=menu)
        more.pack(side="left", padx=(6, 0))
        self.stats = tk.StringVar(value="")
        tk.Label(bar, textvariable=self.stats, bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w").pack(
            fill="x", pady=(7, 0))

        columns = ("sel", "status", "cell", "label", "period", "amount", "actual", "diff", "sources", "reason")
        headings = {"sel": "✓", "status": "状态", "cell": "单元格", "label": "报表项目", "period": "期间",
                    "amount": "应填值", "actual": "现有值", "diff": "差额", "sources": "来源科目",
                    "reason": "方法 / 原因"}
        widths = {"sel": 28, "status": 68, "cell": 108, "label": 150, "period": 44, "amount": 116,
                  "actual": 116, "diff": 116, "sources": 132, "reason": 180}
        anchors = {"sel": "center", "status": "center", "cell": "center", "period": "center",
                   "amount": "e", "actual": "e", "diff": "e"}
        self.tree = ttk.Treeview(body, columns=columns, show="headings", selectmode="browse", height=7)
        for key in columns:
            self.tree.heading(key, text=headings[key])
            self.tree.column(key, width=widths[key], minwidth=max(24, widths[key] - 20),
                             anchor=anchors.get(key, "w"), stretch=True)
        # 列宽按窗口宽度等比重算：缩放或窄窗口下不会把「差额」「方法」挤出可视区。
        theme.fit_columns(self.tree, widths, minimum=26)
        self.tree.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        hscroll = ttk.Scrollbar(body, orient="horizontal", command=self.tree.xview)
        hscroll.grid(row=2, column=0, sticky="ew")
        self.tree.configure(yscrollcommand=scroll.set, xscrollcommand=hscroll.set)
        self.tree.tag_configure("ok", background=theme.OK_SOFT, foreground=theme.OK)
        self.tree.tag_configure("warn", background=theme.WARN_SOFT, foreground=theme.WARN)
        self.tree.tag_configure("bad", background=theme.BAD_SOFT, foreground=theme.BAD)
        self.tree.tag_configure("info", background=theme.INFO_SOFT, foreground=theme.INFO)
        self.tree.tag_configure("muted", background=theme.PAPER, foreground=theme.INK_SOFT)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<Double-1>", lambda _event: self._show_detail())
        self.reason_detail = tk.StringVar(value="")
        self.detail_label = tk.Label(body, textvariable=self.reason_detail, bg=CARD, fg=TX,
                                     font=(FONT, 9), anchor="w", justify="left", wraplength=1100)
        theme.wrap_to_parent(self.detail_label, padding=4)
        self.tree.bind("<<TreeviewSelect>>", self._show_reason)

    def _open_tb_review(self):
        if self.busy or not self.scan:
            return
        theme.fit_window(self.tb_review, 1050, 620, min_width=630, min_height=420)
        self.tb_review.deiconify()
        self.tb_review.lift()
        self.tree.focus_set()

    def _show_reason(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            self.reason_detail.set("")
            self.detail_label.grid_remove()
            return
        try:
            result = self.results[int(selected[0])]
        except (ValueError, IndexError):
            return
        self.reason_detail.set(f"{result.target.label}：{result.reason or '暂无说明'}")
        self.detail_label.grid(row=3, column=0, sticky="ew", pady=(6, 0))

    def _build_log(self):
        """运行日志保留在内存中，按需打开；主界面只显示一行状态。"""
        self.log = tk.Text(self, height=1, wrap="none", state="disabled",
                           font=(theme.FAMILY["mono"], 8))

    def _open_log(self):
        window = tk.Toplevel(self)
        window.title(f"{APP_NAME} · 运行日志")
        theme.fit_window(window, 760, 420, min_width=520, min_height=300)
        window.configure(bg=BG)
        window.transient(self)
        text = tk.Text(window, wrap="none", font=(theme.FAMILY["mono"], 9),
                       bg=CARD, fg=TX, relief="flat", padx=14, pady=12)
        text.pack(fill="both", expand=True, padx=14, pady=14)
        scroll = ttk.Scrollbar(window, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.insert("1.0", self.log.get("1.0", "end").strip() or "暂无运行记录。")
        text.configure(state="disabled")
        ttk.Button(window, text="关闭", command=window.destroy).pack(anchor="e", padx=14, pady=(0, 12))
        window.bind("<Escape>", lambda _event: window.destroy())

    # ---------- 对话面板 ----------

    def _build_chat(self):
        outer = tk.Frame(self, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(1, weight=1)
        self.chat_frame = outer
        self.chat_history = []
        self._chat_pending = None
        self._chat_proposals = []

        head = tk.Frame(outer, bg=CARD)
        head.grid(row=0, column=0, columnspan=2, sticky="ew", padx=14, pady=(12, 6))
        tk.Label(head, image=self.brand_small, bg=CARD, bd=0).pack(side="left", padx=(0, 7))
        tk.Label(head, text="审计对话", bg=CARD, fg=ACC, font=(FONT, 9, "bold")).pack(side="left")
        ttk.Button(head, text="×", style="Ghost.TButton", width=2,
                   command=self._toggle_chat).pack(side="right")

        self.chat_view = tk.Text(outer, state="disabled", wrap="word", relief="flat", borderwidth=0,
                                 bg=CARD, fg=TX, font=(FONT, 9), padx=14, pady=2, cursor="arrow")
        self.chat_view.grid(row=1, column=0, sticky="nsew")
        self.chat_view.tag_configure("me", foreground=ACC, font=(FONT, 9, "bold"), spacing3=3)
        self.chat_view.tag_configure("ai", foreground=TX, spacing3=3, lmargin2=14)
        self.chat_view.tag_configure("sys", foreground=MUTED, font=(FONT, 8), spacing3=3)
        scroll = ttk.Scrollbar(outer, orient="vertical", command=self.chat_view.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        self.chat_view.configure(yscrollcommand=scroll.set)

        self.prop_frame = tk.Frame(outer, bg=CARD)
        self.prop_frame.grid(row=2, column=0, columnspan=2, sticky="ew", padx=14, pady=(8, 0))
        self.prop_frame.columnconfigure(0, weight=1)
        self.prop_tree = ttk.Treeview(self.prop_frame, columns=("sel", "target", "sources"),
                                      show="headings", height=4, selectmode="browse")
        for key, title, width in (("sel", "✓", 30), ("target", "目标", 100), ("sources", "来源", 130)):
            self.prop_tree.heading(key, text=title)
            self.prop_tree.column(key, width=width, anchor="center" if key == "sel" else "w")
        self.prop_tree.grid(row=0, column=0, sticky="ew")
        self.prop_tree.bind("<Button-1>", self._on_prop_click)
        prop_bar = tk.Frame(self.prop_frame, bg=CARD)
        prop_bar.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(prop_bar, text="应用所选", style="Accent.TButton",
                   command=self._apply_proposals).pack(side="left")
        self.prop_frame.grid_remove()

        box = tk.Frame(outer, bg=CARD)
        box.grid(row=3, column=0, columnspan=2, sticky="ew", padx=14, pady=(10, 12))
        box.columnconfigure(0, weight=1)
        self.chat_input = tk.Text(box, height=3, wrap="word", relief="flat", borderwidth=0,
                                  bg=theme.SURFACE_ALT, fg=TX, font=(FONT, 9), padx=10, pady=8,
                                  highlightthickness=1, highlightbackground=BORDER, highlightcolor=ACC)
        self.chat_input.grid(row=0, column=0, sticky="ew")
        self.chat_input.bind("<Return>", self._on_chat_return)
        self.chat_scope = tk.StringVar(value="")
        self.chat_scope_label = tk.Label(box, textvariable=self.chat_scope, bg=theme.SURFACE_ALT, fg=MUTED,
                                         font=theme.font(8), wraplength=370, justify="left", anchor="w", padx=8, pady=8)
        self.chat_scope_label.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.chat_scope_label.grid_remove()
        btns = tk.Frame(box, bg=CARD)
        btns.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self.chat_send_btn = ttk.Button(btns, text="准备发送", style="Accent.TButton", command=self._chat_send)
        self.chat_send_btn.pack(side="right")
        self.chat_clear_btn = ttk.Button(btns, text="清空", command=self._chat_clear)
        self.chat_clear_btn.pack(side="right", padx=8)

    def _toggle_chat(self):
        if self.chat_visible:
            self.chat_frame.place_forget()
            self.chat_visible = False
            return
        height = min(620, max(420, self.winfo_height() - 120))
        self.chat_frame.place(relx=1.0, rely=1.0, anchor="se", x=-16, y=-14, width=430, height=height)
        self.chat_frame.lift()
        self.chat_visible = True
        self.chat_input.focus_set()

    def _on_chat_return(self, event):
        if event.state & 0x0001:
            return None
        self._chat_send()
        return "break"

    def _chat_append(self, role, text):
        prefix = {"me": "我\n", "ai": "AI\n", "sys": "· "}[role]
        self.chat_view.configure(state="normal")
        self.chat_view.insert("end", prefix, role)
        self.chat_view.insert("end", text.strip() + "\n\n", role)
        self.chat_view.configure(state="disabled")
        self.chat_view.see("end")

    def _chat_clear(self):
        self._cancel_chat_preview()
        self.chat_view.configure(state="normal")
        self.chat_view.delete("1.0", "end")
        self.chat_view.configure(state="disabled")
        self.chat_history = []
        self._chat_proposals = []
        self.prop_frame.grid_remove()

    def _analyze_movements(self):
        """变动分析：本地先出确定性摘要，启用 AI 时再让其解释同一批事实。"""
        if not self.rows:
            self._chat_append("sys", "先读取科目余额")
            if not self.chat_visible:
                self._toggle_chat()
            return
        try:
            facts = analysis.build_facts(self.rows)
        except ValueError as exc:
            if not self.chat_visible:
                self._toggle_chat()
            self._chat_append("sys", str(exc))
            return
        if not self.chat_visible:
            self._toggle_chat()
        period = facts["subject"]
        self._chat_append("sys", f"{period['year']}-{period['month']:02d} · 变动前 {len(facts['movements'])} 项")
        self._chat_append("sys", analysis.summarize(facts))
        if self.store is None or not self.store.has_key or not self.store.data.get("ai_enabled"):
            return
        self._chat_send("请依据给定账套事实，说明主要变动的原因方向与需要追加核查的事项。"
                        "只能引用事实中的科目与金额，不确定就说明缺少哪些资料。", extra={"facts": facts})

    def _chat_send(self, question=None, extra=None):
        if self.busy:
            return
        if question is None and self._chat_pending is not None:
            self._send_chat_preview()
            return
        text = (self.chat_input.get("1.0", "end") if question is None else question).strip()
        if not text:
            return
        if self.store is None or not self.store.has_key:
            self._chat_append("sys", "未配置 Key")
            return
        if not self.store.data.get("ai_enabled"):
            self._chat_append("sys", "AI 未启用")
            return
        if ai_module.audit_scope(text) == "offtopic":
            self._chat_append("sys", "本通道用于审计任务，未发送离题问题。")
            return
        revision = self._context_revision
        try:
            history = list(self.chat_history[-8:])
            context = ai_module.conversation_payload(text,
                [result for result in self.results if result.status != "protected"][:30], list(self.rows), history)
            context["scope"]["total_targets"] = len(self.results)
            context["knowledge_refs"] = deepcopy(self.knowledge_refs)
            if extra:
                context = {**context, **extra}
            report_names = ((context.get("facts") or {}).get("account_scope") or {}).get("reports", [])
            context, refs, entries = ai_module.inject_skills(" ".join([text, *report_names]), context)
            client = ai_module.DeepSeekClient.from_store(self.store)
        except (ai_module.AIError, settings.SettingsError, ValueError) as exc:
            self._chat_append("sys", str(exc))
            return
        self._chat_pending = (revision, text, history, context, client, refs, entries)
        self.chat_input.configure(state="normal")
        if question is not None:
            self.chat_input.delete("1.0", "end")
            self.chat_input.insert("1.0", text)
        self.chat_input.configure(state="disabled")
        scope = ["当前问题", *request_scope(context)]
        if history:
            scope.append(f"最近对话 {len(history)} 条")
        self.chat_scope.set(f"{client.base_url} · {client.model}\n发送范围：" + "；".join(scope))
        self.chat_scope_label.grid()
        self.chat_send_btn.configure(text="发送")
        self.chat_clear_btn.configure(text="取消", command=self._cancel_chat_preview)
        self.chat_send_btn.focus_set()

    def _cancel_chat_preview(self):
        self._chat_pending = None
        self.chat_input.configure(state="normal")
        self.chat_scope_label.grid_remove()
        self.chat_send_btn.configure(text="准备发送")
        self.chat_clear_btn.configure(text="清空", command=self._chat_clear)

    def _send_chat_preview(self):
        revision, text, history, context, client, refs, entries = self._chat_pending
        self._cancel_chat_preview()
        if revision != self._context_revision:
            self._chat_append("sys", "主体、期间、模板或复核资料已变化，请重新预览后发送。")
            return
        self.chat_input.delete("1.0", "end")
        self._chat_append("me", text)
        detail = f"附 {len(context['targets'])} 个字段 / {len(context['candidates'])} 个科目"
        scope = (context.get("facts") or {}).get("account_scope") or {}
        if scope.get("reports"):
            detail += " / " + "、".join(scope["reports"])
        self._chat_append("sys", detail)
        self.chat_history.append({"role": "user", "content": text})

        def work():
            try:
                answer = client.converse(text, history, context)
                answer.update(knowledge_refs=refs, knowledge_note=context.get("knowledge_note", ""), skill_hits=len(entries))
                return answer
            except ai_module.AIError as exc:
                return {"intent": "error", "answer": str(exc), "proposals": []}

        self._async("对话请求中…", work, self._on_chat_answer)

    def _on_chat_answer(self, answer):
        if answer.get("intent") == "error":
            self._chat_append("sys", answer["answer"])
            if self.chat_history and self.chat_history[-1]["role"] == "user":
                self.chat_history.pop()
            return
        self._chat_append("ai", answer["answer"])
        self.chat_history.append({"role": "assistant", "content": answer["answer"]})
        hits = answer.get("knowledge_refs") or []
        if hits:
            self._chat_append("sys", "依据内置知识库：" + " · ".join(
                f"[{item['citation_id']}] {item['title'][:26]}" for item in hits[:5]))
        for value in (answer.get("warnings") or [])[:5]:
            self._chat_append("sys", f"⚠ 事实中无此金额：{value}")
        for code in (answer.get("unknown_codes") or [])[:5]:
            self._chat_append("sys", f"⚠ 账套中无此编码：{code}")
        for warning in answer.get("citation_warnings", []):
            self._chat_append("sys", "⚠ " + warning)
        if answer.get("intent") == "offtopic":
            return
        self._set_chat_proposals(answer.get("proposals", []))

    def _draft_notes(self):
        self._draft_document("notes")

    def _draft_report(self):
        self._draft_document("report")

    def _draft_document(self, scope):
        """保留旧入口的明确提示，未完成的生成流程不能发送数据或导出。"""
        messagebox.showinfo("功能待实现", "附注与报告生成仍待实现；可按报表项目整册制作底稿，或辅助复核现有文档。",
                            parent=self)

    def _draft_tb(self):
        if self.busy:
            return
        if self.store is None or not self.store.has_key or not self.store.data.get("ai_enabled"):
            messagebox.showinfo("需要模型服务", "先在「设置」配置并启用模型服务，或选择「仅本地匹配」。",
                                parent=self)
            return
        if self.scan is None:
            self._recognize(use_ai=True)
            return
        try:
            client = ai_module.DeepSeekClient.from_store(self.store)
        except (ai_module.AIError, settings.SettingsError) as exc:
            messagebox.showwarning("模型服务不可用", str(exc), parent=self)
            return
        results, rows = deepcopy(self.results), tuple(self.rows)
        self._async("正在整理可由 AI 补配的字段…", lambda: ai_module.tb_draft_batches(results, rows),
                    lambda batches: self._confirm_tb_draft(client, results, rows, batches))

    def _confirm_tb_draft(self, client, results, rows, batches):
        if not batches:
            self._apply_tb_draft([])
            self._save_ai_tb()
            return
        revision, scan = self._context_revision, self.scan
        count = sum(len(batch["targets"]) for batch in batches)
        if not messagebox.askokcancel(
            "AI 制作 TB", f"发送至：{client.base_url} · {client.model}\n\n"
            f"发送范围：{count} 个待匹配字段，以及相关科目路径、余额和发生额。不发送完整工作簿。\n\n"
            "通过校验的账面数（含模板旧金额）将写入新副本并重算；原模板、公式、审定数和调整不改。", parent=self
        ) or revision != self._context_revision:
            self.scan_state.set("未发送；本地匹配结果保留")
            return

        def work():
            if fields.file_digest(scan.path) != scan.digest:
                raise ValueError("模板文件已被修改，请重新识别后再制作 TB。")
            decisions = []
            for batch in batches:
                try:
                    decisions.extend(ai_module.review(client, results, rows, payload=batch, include_unconfirmed=True))
                except ai_module.AIError as exc:
                    return decisions, f"AI 补配未全部完成：{exc}。已保留本地可确认结果。"
            return decisions, ""

        def done(value):
            decisions, warning = value
            self._apply_tb_draft(decisions)
            self._save_ai_tb(warning)

        self._async(f"AI 正在处理 {count} 个字段…", work, done)

    def _apply_tb_draft(self, decisions):
        results = deepcopy(self.results)
        eligible = [item for item in results if item.status in {"ambiguous", "unmatched"}]
        matching.apply_ai_suggestions(eligible, [item for item in decisions if item["action"] == "fill"], self.rows)
        matching.select_tb_writes(eligible)
        matching.validate_claims(results)
        accepted = {item.target.id: item for item in eligible if item.selected and item.status == "matched"}
        suggestions = {item["target_id"]: item["unconfirmed_codes"] for item in decisions if item.get("unconfirmed_codes")}
        names = {row.code: row.name for row in self.rows}
        for item in self.results:
            codes = suggestions.get(item.target.id)
            if codes and item.status in {"ambiguous", "unmatched"}:
                item.status = "ambiguous"
                item.reason = "AI 建议核对：" + "、".join(f"{names[code]}（{code}）" for code in codes) + "；未填入"
        self.results = [accepted.get(item.target.id, item) for item in self.results]
        matching.select_tb_writes(self.results)
        self.filter_var.set("需我处理")
        self._refresh_tree()
        note = f" · {len(suggestions)} 项来源建议未写入" if suggestions else ""
        self.scan_state.set(f"草稿已就绪 · AI 补配 {len(accepted)} 项{note}")
        self._audit("ai_tb_draft", filled=len(accepted))

    def _save_ai_tb(self, warning=""):
        scan, results, rows = deepcopy(self.scan), deepcopy(self.results), tuple(self.rows)
        subject = self._subject_label()
        loaded_subject = getattr(self, "loaded_subject", None)
        issues = workbook.template_context_issues(
            scan, getattr(loaded_subject, "name", "") if loaded_subject else "")
        if issues:
            message = "\n\n".join(issues) + "\n\n是否确认借用该模板格式，按当前账套和期间继续生成？"
            if not messagebox.askyesno("模板与账套不一致", message, parent=self):
                self.scan_state.set("已取消生成 · 模板与账套主体或期间不一致")
                self._log("已取消生成：模板与账套主体或期间不一致。")
                return
        selected = sum(item.selected for item in results)
        has_confirmed = any(item.target.basis == "book" and item.status == "matched" and
                            item.difference is not None and
                            abs(item.difference) * item.target.unit_factor < Decimal("0.005") for item in results)
        unresolved = [item for item in results if matching.tb_review_item(item, rows)]
        audited = sum(not item.selected and item.status != "protected" and not has_value(item.target.value)
                      and item.target.basis == "audited" and not any(source.basis == "audited" for source in item.sources)
                      for item in results)
        output = workbook.tb_output_path(scan.path)
        report = output.with_name(f"{output.stem}-待处理.csv")

        def work():
            error = ""
            rejected = False
            try:
                saved = workbook.write_results(scan, results, output, rows=rows, allow_empty=has_confirmed,
                                                preserve_tb_balance=True, source_subject=loaded_subject) if selected or has_confirmed else None
            except workbook.TBBalanceRegression as exc:
                saved, checks, error, rejected = None, exc.checks, str(exc), True
            else:
                try:
                    checks = workbook.tb_balance_checks(saved, scan) if saved else []
                except (OSError, ValueError, KeyError) as exc:
                    checks = []
                    error = f"无法读取重算结果：{exc}"
            notes = workbook.tb_balance_summary(checks, results) if checks else (
                ["重算后未识别到可核验的合计。"] if saved else ["没有可写入的金额，未生成 Excel。"])
            gaps = matching.tb_ledger_gaps(results, rows)
            notes.extend(f"{'期初' if period == 'opening' else '期末'}非零科目未确认完整入表：{code} {name} {fmt_amount(amount)} 元"
                         for period, code, name, amount in gaps)
            if audited:
                notes.append(f"{audited} 个空白审定数未自动填列，须提供独立审定来源。")
            notes.extend(filter(None, (scan.period_warning, warning, error)))
            try:
                pending = [item for item in results if item.selected] + unresolved if rejected else unresolved
                workbook.export_report(report, pending, subject=subject, unit=scan.unit, warnings=notes)
            except OSError as exc:
                return saved, checks, len(gaps), f"待处理清单未保存：{exc}", rejected
            return saved, checks, len(gaps), f"核对与待处理清单：{report}", rejected

        def done(value):
            saved, checks, gap_count, report_message, rejected = value
            if saved:
                self._on_written(saved, scan, results, subject, notify=False)
            failures = sum(workbook.tb_has_gap(difference) for *_, difference in checks)
            unknown = len({(item.target.sheet, item.target.period, item.target.basis)
                           for item in results if item.target.measure == "balance"} -
                          {(sheet, period, basis) for sheet, period, basis, *_ in checks})
            unknown += sum(difference is None for *_, difference in checks)
            balance = f"{failures} 处不平、{unknown} 处未核验" if failures or unknown else (
                "已核验的合计平衡" if checks else "未核验平衡")
            state = "已生成待复核副本" if saved and (failures or unknown or gap_count or unresolved or audited or warning) else "已生成 TB"
            pending_count = len(unresolved) + (selected if rejected else 0)
            self.scan_state.set(f"{state if saved else '未写入'} · {balance} · 待处理 {pending_count} 项")
            first_gap = next(((sheet, difference) for sheet, _, _, _, _, difference in checks
                              if workbook.tb_has_gap(difference)), None)
            if first_gap:
                balance += f"（{first_gap[0]}差额 {fmt_amount(first_gap[1])} 元）"
            if gap_count:
                balance += f"；{gap_count} 个非零科目待核对入表"
            if audited:
                balance += f"；{audited} 个空白审定数需独立来源"
            output_message = (f"已生成副本（更新 {selected} 项）：{saved}" if saved else
                              ("本次填列会使原本平衡的表失衡，未发布 Excel。" if rejected else "没有可写入金额，未生成 Excel。"))
            messagebox.showinfo("TB 制作结果",
                                f"{output_message}\n\n{balance}；{pending_count} 个字段待处理。"
                                f"\n{report_message}", parent=self)

        self._async("正在生成 TB、重算并检查平衡…", work, done)

    def _build_all_papers(self):
        self._draft_document("paper")

    def _read_all_journals(self):
        """一次会话读取全部一级科目的序时账；失败不阻断出表，抽凭表留空待补。"""
        subject = getattr(self, "loaded_subject", None)
        if subject is None or not self.rows:
            return {}
        codes = [row.code for row in self.rows if (row.level or 1) == 1 and row.code]
        if not codes:
            return {}
        self._log(f"读取序时账：{len(codes)} 个一级科目…")
        self.update_idletasks()
        try:
            return dxn.read_journals(subject, codes, self.install_var.get().strip())
        except Exception as exc:
            self._log(f"序时账读取失败，抽凭表留空：{exc}", error=True)
            return {}

    def _sample_reader(self):
        """有模型时由模型挑样本；科目多时只对前若干个用模型，其余走规则抽样。"""
        if self.store is None or not self.store.has_key or not self.store.data.get("ai_enabled"):
            return None
        try:
            client = ai_module.DeepSeekClient.from_store(self.store)
        except Exception as exc:
            self._log(f"模型不可用，抽凭改为规则抽样：{exc}", error=True)
            return None
        budget = {"left": 20}

        def sampler(name, journal):
            if budget["left"] <= 0 or not journal:
                return sampling.pick(journal), "规则抽样"
            budget["left"] -= 1
            return sampling.pick_with_ai(client, name, journal)

        return sampler

    def _draft_paper(self):
        if self.busy:
            return
        if not self.rows or self.loaded_subject is None:
            messagebox.showinfo("缺少科目余额", "请先在「对话」读取科目余额并确认主体、期间。", parent=self)
            return
        self._save_signers()
        PaperDialog(self, "paper")

    def _set_knowledge_refs(self, refs):
        if not 1 <= len(refs) <= 5 or any(not item.get("excerpt") for item in refs):
            raise ValueError("请选择 1–5 份含正文的知识片段。")
        self.knowledge_refs = [{"citation_id": f"K{index + 1}", "title": str(item["title"])[:200],
                                "source": str(item["source"])[:30], "locator": str(item["locator"])[:700],
                                "excerpt": str(item["excerpt"])[:1500]} for index, item in enumerate(refs)]
        self._context_revision += 1
        self._chat_clear()
        workspace.refresh_context(self)

    def _attach_review_document(self, role, after=None):
        if self.busy:
            return
        path = filedialog.askopenfilename(title=f"选择待复核{role}，不会加入参考知识库", filetypes=[
            ("待复核资料", "*.txt *.md *.docx *.pdf")])
        if not path:
            return

        def done(value):
            text, digest = value
            self.review_document = {"role": role, "name": Path(path).name, "sha256": digest,
                                    "text": text[:12000], "truncated": len(text) > 12000,
                                    "scope": "仅提取文字；不包含图片、扫描内容、版式或未发送部分。"}
            self._context_revision += 1
            self._chat_clear()
            workspace.refresh_context(self)
            if after:
                after()
        self._async(f"正在读取待复核{role}（仅本机）…", lambda: knowledge.read_document(path), done)

    def _agent_review(self, role="TB"):
        if self.busy:
            return
        # 知识库已内置并在对话中自动检索，无需先手工选用条目。
        if role == "TB" and not self.results:
            workspace.navigate(self, "agent")
            messagebox.showinfo("缺少 TB", "请先读取账套并制作 TB 草稿，再进行知识库复核。", parent=self)
            return
        if role in {"附注", "底稿", "报告"} and (not self.review_document or self.review_document["role"] != role):
            self._attach_review_document(role, after=lambda: self._agent_review(role))
            return
        if not self.chat_visible:
            self._toggle_chat()
        extra = {"review_role": role}
        if role in {"附注", "底稿", "报告"}:
            extra["review_document"] = deepcopy(self.review_document)
        self._chat_send(f"请辅助复核本次提供的{role}。逐项说明问题、涉及字段或文字、引用的知识编号[K1]及来源适用性、"
                        "需要补充的证据和建议。金额只引用本地事实，不自行改写；没有资料不能判定通过。"
                        "若仅发送片段或缺少TB，明确限制，不声称完成全表勾稽、全部审计程序或正式报告签发。", extra=extra)

    def _set_chat_proposals(self, proposals):
        self._chat_proposals = list(proposals)
        for item in self.prop_tree.get_children():
            self.prop_tree.delete(item)
        if not proposals:
            self.prop_frame.grid_remove()
            return
        for index, proposal in enumerate(proposals):
            self.prop_tree.insert("", "end", iid=str(index),
                                  values=("☑", proposal["target_id"], "; ".join(proposal["source_codes"])))
        self.prop_frame.grid()

    def _on_prop_click(self, event):
        if self.prop_tree.identify_region(event.x, event.y) != "cell":
            return None
        if self.prop_tree.identify_column(event.x) != "#1":
            return None
        iid = self.prop_tree.identify_row(event.y)
        if iid:
            current = self.prop_tree.set(iid, "sel")
            self.prop_tree.set(iid, "sel", "☐" if current == "☑" else "☑")
        return "break"

    def _apply_proposals(self):
        if self.busy or self.scan is None:
            return
        picked = [self._chat_proposals[int(iid)] for iid in self.prop_tree.get_children()
                  if self.prop_tree.set(iid, "sel") == "☑"]
        if not picked:
            self._chat_append("sys", "未勾选提案")
            return
        targets = {result.target.id: result for result in self.results}
        subset = [targets[item["target_id"]] for item in picked if item["target_id"] in targets]
        if not subset:
            self._chat_append("sys", "提案目标已失效")
            return
        applied, notes = matching.apply_ai_suggestions(subset, picked, self.rows)
        matching.validate_claims(self.results)
        self._refresh_tree()
        self._chat_append("sys", f"已应用 {applied} 条，待确认 {len(notes)} 条")
        for note in notes[:3]:
            self._chat_append("sys", note)
        self._audit("ai_proposal_applied", count=applied,
                    items=[{"cell": item["target_id"], "sources": item["source_codes"]} for item in picked])
        self.prop_frame.grid_remove()
        self._chat_proposals = []

    # ---------- 线程与日志 ----------

    def _pump(self):
        try:
            while True:
                self.queue.get_nowait()()
        except queue.Empty:
            pass
        except Exception as exc:
            self._set_busy(False)
            self._log(f"界面回调失败：{exc}", error=True)
        finally:
            if not self._close_after_agent_when_idle():
                self.after(80, self._pump)

    def _close_after_agent_when_idle(self):
        """用户确认「停止并退出」后，等本轮 Agent 收尾（含本地写入）再关窗。

        返回 True 表示本窗口已销毁，调用方不再续排 `_pump`。
        """
        if not getattr(self, "_close_after_agent", False):
            return False
        if getattr(self, "agent_running", False):
            return False
        self._close_after_agent = False
        self._save_signers()
        self.destroy()
        return True

    def _post(self, action):
        self.queue.put(action)

    def _log(self, message, error=False):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.configure(state="normal")
        self.log.insert("end", f"[{stamp}] {'!! ' if error else ''}{message}\n")
        self.log.see("end")
        self.log.configure(state="disabled")
        self.status_var.set(message if len(message) < 60 else message[:57] + "…")

    def _thread_log(self, message):
        self._post(lambda: self._log(message))

    def _set_busy(self, busy, text=""):
        self.busy = busy
        if hasattr(self, "agent_live") and (not busy or self.active_page == "agent"):
            from . import agent_ui
            agent_ui._live_status(self, text if busy else "")
        self.home_excel.configure(state="disabled" if busy else "normal")
        self.home_read.configure(state="disabled" if busy or self.current_subject is None else "normal")
        if busy:
            self.progress.grid(row=1, column=0, sticky="w", pady=(5, 0))
            self.progress.start(12)
            self.status_var.set(text)
        else:
            self.progress.stop()
            self.progress.grid_remove()

    def _async(self, text, work, done=None, *, guard_context=True, on_error=None):
        if self.busy:
            messagebox.showinfo("请稍候", "当前任务尚未完成。", parent=self)
            return
        self._set_busy(True, text)
        self._log(text)
        revision = self._context_revision if guard_context else None

        def runner():
            try:
                value = work()
            except Exception as exc:
                if on_error:
                    self._post(lambda exc=exc: self._finish_ok(text, exc, on_error, revision))
                    return
                detail = traceback.format_exc(limit=3)
                self._post(lambda exc=exc, detail=detail: self._finish_error(text, exc, detail))
            else:
                self._post(lambda: self._finish_ok(text, value, done, revision))

        threading.Thread(target=runner, daemon=True).start()

    def _finish_error(self, text, exc, detail):
        self._set_busy(False)
        self._log(f"{text}失败：{exc}", error=True)
        for line in detail.strip().splitlines()[-2:]:
            self._log("  " + line.strip(), error=True)
        if text.startswith(("正在探测鼎信诺", "正在扫描鼎信诺", "正在读取项目底稿")):
            self._source_hint(f"{text.rstrip('…')}失败：{exc}")
        messagebox.showerror("操作未完成", str(exc), parent=self)

    def _finish_ok(self, text, value, done, revision=None):
        self._set_busy(False)
        if revision is not None and revision != self._context_revision:
            self._log("操作期间参数已变化，已丢弃旧任务结果，请重新操作。")
            return
        try:
            if done:
                done(value)
        except Exception as exc:
            self._log(f"{text}后处理失败：{exc}", error=True)
            messagebox.showerror("操作未完成", str(exc), parent=self)

    # ---------- 数据源 ----------

    def _source_hint(self, message=""):
        """来源加载失败时报在卡片内，并自动展开收起的选择区。"""
        self.source_hint_var.set(message)
        if not message:
            self.source_hint.grid_remove()
            return
        if not self.home_source.winfo_manager():
            self.show_source()
        self.source_hint.grid()

    def _choose_install(self):
        if self.busy:
            return
        path = filedialog.askdirectory(title="选择鼎信诺安装或服务目录（含 bin\\mysqld.exe）")
        if path:
            self.install_var.set(path)
            self._scan_projects()

    def _autodetect(self):
        if self.busy:
            return
        self._source_hint("")
        self._async("正在探测鼎信诺安装目录…", dxn.discover_installations, self._on_installations)

    def _on_installations(self, found):
        if not found:
            self._source_hint("未发现鼎信诺安装目录。请用「浏览…」选择含 bin\\mysqld.exe 的上级目录。")
            self._log("未发现鼎信诺安装目录，请用“选择…”指定 bin 的上级目录。")
            return
        self._source_hint("")
        self.install_var.set(str(found[0]))
        self._log(f"已定位鼎信诺服务目录：{found[0]}")
        self._scan_projects()

    def _scan_projects(self):
        self._source_hint("")
        path = self.install_var.get().strip()
        self._async("正在扫描鼎信诺项目…", lambda: dxn.scan_projects(path), self._on_projects)

    def _on_projects(self, projects, *, selected=None):
        self.projects = list(projects)
        names = [Path(item).name or str(item) for item in self.projects]
        project_values = [name if names.count(name) == 1 else f"{name} · {item}"
                          for name, item in zip(names, self.projects)]
        self.project_box.configure(values=project_values)
        self._fit_popdown(self.project_box, project_values)
        if not self.projects:
            self.project_full.set("")
            self.project_var.set("")
            self._source_hint("未找到含科目余额数据库的项目目录。请确认安装目录选择正确，或重新扫描。")
            self._log("未找到含科目余额数据库的项目目录。")
            return
        self._source_hint("")
        self._log(f"发现 {len(self.projects)} 个项目。")
        self.project_box.current(self.projects.index(selected) if selected else 0)
        if selected:
            self.project_full.set(str(selected))
        else:
            self._load_subjects()

    def _load_subjects(self):
        index = self.project_box.current()
        if index < 0 or index >= len(self.projects):
            return
        self._source_hint("")
        project = self.projects[index]
        self.project_full.set(str(project))
        self._async("正在读取项目底稿信息…", lambda: dxn.list_subjects(str(project)), self._on_subjects)

    def _on_subjects(self, subjects, *, selected=None):
        self.subjects = list(subjects)
        labels = [item.label for item in self.subjects]
        self.subject_box.configure(values=labels)
        self._fit_popdown(self.subject_box, labels)
        if not labels:
            self.current_subject = None
            self.subject_var.set("")
            self.subject_full.set("")
            self._source_hint("该项目未识别到可用主体。请更换项目，或检查项目底稿信息是否完整。")
            self._log("该项目未识别到可用主体。")
            return
        self._source_hint("")
        self._log(f"识别到 {len(labels)} 个主体 / 期间。")
        self.subject_box.current(self.subjects.index(selected) if selected else 0)
        self._on_subject()

    def _on_subject(self, _event=None):
        index = self.subject_box.current()
        if index < 0 or index >= len(self.subjects):
            return
        self.current_subject = self.subjects[index]
        self.subject_full.set(getattr(self.current_subject, "label", self.current_subject.name))
        self.year_var.set(str(self.current_subject.year))
        self.month_var.set(str(self.current_subject.month))

    def _pick_subject(self):
        """完整名称选择：下拉框放不下的长主体名在这里完整展示并可搜索。"""
        if not self.subjects:
            messagebox.showinfo("尚未识别主体", "请先扫描项目并读取项目底稿信息。", parent=self)
            return
        labels = [item.label for item in self.subjects]
        dialog = SubjectPicker(self, labels, max(0, self.subject_box.current()))
        if dialog.result is None:
            return
        self.subject_box.current(dialog.result)
        self._on_subject()

    def _read_ledger(self):
        if self.busy:
            return
        if self.current_subject is None:
            messagebox.showwarning("缺少主体", "请先选择主体单位。", parent=self)
            return
        try:
            year = int(self.year_var.get())
            month = int(self.month_var.get())
        except ValueError:
            messagebox.showwarning("期间不完整", "请选择有效的年度与截止月份。", parent=self)
            return
        if not (1900 <= year <= 2200 and 1 <= month <= 12):
            messagebox.showwarning("期间不合法", "年度需在 1900–2200，月份需在 1–12。", parent=self)
            return
        subject = Subject(self.current_subject.id, self.current_subject.name, year, month,
                          self.current_subject.project_path, self.current_subject.source_path,
                          self.current_subject.ledger_id)
        install = self.install_var.get().strip()
        self._invalidate_review(clear_ledger=True)
        self._async("正在校验并复制科目余额（原库只读）…",
                    lambda: dxn.read_ledger(subject, install, self._thread_log),
                    lambda rows: self._on_ledger(rows, subject))

    def _on_ledger(self, rows, subject):
        self._invalidate_review()
        self.rows = list(rows)
        self.loaded_subject = subject
        if not self.rows:
            self.ledger_state.set("未读到科目")
            self._log("未读到任何科目记录。")
            return
        self.ledger_state.set(f"已读取 {len(self.rows)} 个科目")
        self._log(f"科目余额读取完成：{len(self.rows)} 个科目，"
                  f"编码 {self.rows[0].code}–{self.rows[-1].code}。")
        workspace.refresh_context(self)
        from . import evidence_ui
        if hasattr(self, 'intake_status'):
            evidence_ui.activate_project(self, interactive=False)

    # ---------- 模板识别 ----------

    def _periods(self):
        value = self.period_var.get()
        return ("opening", "ending") if value == "both" else (value,)

    def _recognize(self, *, use_ai=False, open_review=False, preview=None, on_error=None):
        if self.busy:
            return
        path = self.template_var.get().strip()
        if not path:
            messagebox.showwarning("缺少模板", "请先选择模板文件。", parent=self)
            return
        if not self.rows:
            messagebox.showwarning("缺少科目余额", "请先连接鼎信诺或导入企业 Excel。", parent=self)
            return
        unit = self.unit_var.get()
        periods = self._periods()
        rows = tuple(self.rows)
        subject = getattr(self, "loaded_subject", None)
        self._invalidate_review()

        def work():
            excel_source.verify(subject)
            scan = fields.scan_template(path, periods, unit)
            workbook.validate_source_context(scan, [], rows)
            scan.source_digest = ledger_digest(rows)
            return scan, matching.match_fields(scan.fields, list(rows))

        self._recognize_started = time.perf_counter()

        def done(value):
            self._on_scanned(value)
            if use_ai:
                self._draft_tb()
            elif open_review:
                self._open_tb_review()

        if preview:
            self._async("正在识别模板字段并匹配…", work, preview, on_error=on_error)
        else:
            self._async("正在识别模板字段并匹配…", work, done if use_ai or open_review else self._on_scanned)

    def _on_scanned(self, value):
        scan, results = value
        self.scan = scan
        self.results = results
        self.filter_var.set("全部")
        self.review_query.set("")
        elapsed = time.perf_counter() - getattr(self, "_recognize_started", time.perf_counter())
        self.scan_state.set(f"{len(self.results)} 个字段，单位：{scan.unit}，{elapsed:.2f} 秒")
        self._log(f"模板识别完成：{len(self.results)} 个字段，金额单位 {scan.unit}，"
                  f"匹配 {len(self.rows)} 个科目，耗时 {elapsed:.2f} 秒。")
        for warning in scan.warnings:
            self._log("提示：" + warning)
        self._refresh_tree()

    # ---------- 结果表 ----------

    def _schedule_review_search(self, *_args):
        if getattr(self, "_search_timer", None):
            self.after_cancel(self._search_timer)
        self._search_timer = self.after(150, self._refresh_tree)

    def _visible_results(self):
        mode = self.filter_var.get()
        query = self.review_query.get().strip().casefold()
        return [(i, item) for i, item in enumerate(self.results)
                if review.visible(item, self.rows, mode, query)]

    def _row_values(self, result):
        target = result.target
        return (
            "☑" if result.selected else "☐",
            STATUS_LABEL.get(result.status, result.status),
            target.id,
            target.label,
            "期初" if target.period == "opening" else "期末",
            fmt_amount(result.amount, result.target.unit_factor),
            fmt_amount(target.value, result.target.unit_factor) if not target.is_formula else "公式",
            fmt_amount(result.difference, result.target.unit_factor),
            "; ".join(f"{row.code} {row.name}" for row in result.sources),
            result.reason or "",
        )

    def _refresh_tree(self):
        if getattr(self, "_search_timer", None):
            self.after_cancel(self._search_timer)
            self._search_timer = None
        self.tree.delete(*self.tree.get_children())
        self.reason_detail.set("")
        for index, result in self._visible_results():
            self.tree.insert("", "end", iid=str(index), values=self._row_values(result),
                             tags=(STATUS_TAG.get(result.status, "muted"),))
        self._refresh_stats()

    def _refresh_row(self, iid):
        try:
            result = self.results[int(iid)]
        except (ValueError, IndexError):
            return
        if self.tree.exists(iid):
            if not review.visible(result, self.rows, self.filter_var.get(), self.review_query.get().strip().casefold()):
                self.tree.delete(iid)
                self.reason_detail.set("")
                return
            self.tree.item(iid, values=self._row_values(result),
                           tags=(STATUS_TAG.get(result.status, "muted"),))

    def _refresh_stats(self):
        workspace.refresh_context(self)
        warning = self.scan.period_warning if self.scan else ""
        self.period_state.set(warning)
        if warning:
            self.period_notice.pack(fill="x", after=self.tb_review_summary, pady=(0, 8))
        else:
            self.period_notice.pack_forget()
        if not self.results:
            self.stats.set("")
            return
        visible = self.tree.get_children()
        selected = sum(item.selected for item in self.results)
        hidden = selected - sum(self.results[int(i)].selected for i in visible)
        overwrite = sum(item.selected and item.overwrite for item in self.results)
        self.stats.set(f"显示 {len(visible)} / {len(self.results)} 项  ·  共勾选 {selected} 项"
                       f"（覆盖 {overwrite}，筛选外 {hidden}）  ·  Ctrl+F 搜项目、科目或单元格，Esc 清空")

    def _current_result(self):
        selection = self.tree.selection()
        if not selection:
            return None
        try:
            return self.results[int(selection[0])]
        except (ValueError, IndexError):
            return None

    def _on_click(self, event):
        if self.tree.identify_region(event.x, event.y) != "cell":
            return None
        if self.tree.identify_column(event.x) != "#1":
            return None
        iid = self.tree.identify_row(event.y)
        if iid:
            self._toggle(iid)
        return "break"

    def _on_space(self, _event):
        result = self._current_result()
        if result is not None:
            self._toggle(str(self.results.index(result)))
        return "break"

    def _toggle(self, iid):
        if self.busy:
            return
        try:
            result = self.results[int(iid)]
        except (ValueError, IndexError):
            return
        if not review.writable(result):
            self._log(f"{result.target.id} 不能勾选（{result.reason or '公式或缺少依据'}）。")
            return
        if result.selected:
            result.selected = False
            result.overwrite = False
        else:
            if has_value(result.target.value):
                if not messagebox.askyesno(
                        "覆盖确认",
                        f"{result.target.id} 已有值 {result.target.value}，应填 {fmt_amount(result.amount, result.target.unit_factor)}。\n"
                        "确定允许覆盖该已有值？", parent=self):
                    return
                result.overwrite = True
            result.selected = True
        self._refresh_row(iid)
        self._refresh_stats()

    def _select_all_fillable(self):
        if self.busy:
            return
        added = review.change_selection((r for _, r in self._visible_results()), True)
        self._refresh_tree()
        self._log(f"当前列表已新增勾选 {added} 项，跳过已有值和未确认字段。")

    def _clear_selection(self):
        if self.busy:
            return
        removed = review.change_selection((r for _, r in self._visible_results()), False)
        self._refresh_tree()
        self._log(f"当前列表已取消勾选 {removed} 项。")

    def _allow_overwrite(self):
        if self.busy:
            return
        selection = self.tree.selection()
        result = self._current_result()
        if result is None or not result.selected:
            messagebox.showinfo("请先选择", "请在表格中选中一行已勾选的结果。", parent=self)
            return
        if not has_value(result.target.value):
            messagebox.showinfo("无需覆盖", "该单元格当前为空。", parent=self)
            return
        result.overwrite = True
        self._refresh_row(selection[0])
        self._refresh_stats()
        self._log(f"{result.target.id} 已标记允许覆盖。")

    def _show_detail(self):
        result = self._current_result()
        if result is None:
            return
        lines = [f"目标：{result.target.id}（{result.target.label}）",
                 f"期间：{'期初' if result.target.period == 'opening' else '期末'}　"
                 f"口径：{'审定' if result.target.basis == 'audited' else '账面'}　"
                 f"口径类型：{result.target.measure}",
                 f"状态：{STATUS_LABEL.get(result.status, result.status)}　方法：{result.method or '-'}",
                 f"应填值：{fmt_amount(result.amount, result.target.unit_factor)}　"
                 f"现有值：{fmt_amount(result.target.value, result.target.unit_factor)}　"
                 f"差额：{fmt_amount(result.difference, result.target.unit_factor)}",
                 "", "来源科目："]
        for row in result.sources:
            lines.append(f"  {row.code} {row.name}（{row.path or row.name}）期初 {fmt_amount(row.opening)} "
                         f"期末 {fmt_amount(row.ending)} 借 {fmt_amount(row.debit)} 贷 {fmt_amount(row.credit)}")
        lines += ["", "原因：" + (result.reason or "-")]
        messagebox.showinfo(f"明细 · {result.target.id}", "\n".join(lines), parent=self)

    # ---------- 人工指定来源 ----------

    def _manual_source(self):
        if self.busy or self.scan is None:
            return
        result = self._current_result()
        if result is None:
            messagebox.showinfo("请先选择", "请在表格中选中一个目标字段。", parent=self)
            return
        if result.status == "protected":
            messagebox.showinfo("公式受保护", "该单元格为公式，不允许写入。", parent=self)
            return
        dialog = SourceDialog(self, result, self.rows)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        check = matching.resolve_match(result.target, dialog.result, method="manual", rows=self.rows)
        result.sources, result.amount = check.sources, check.amount
        result.status, result.method, result.reason = check.status, check.method, check.reason
        result.selected, result.overwrite = check.selected, False
        matching.validate_claims(self.results)
        self._refresh_tree()
        self._log(f"{result.target.id} 已人工指定来源：{', '.join(check.source_ids) or '无'}（{check.status}）")

    # ---------- AI ----------

    def _sync_ai_state(self):
        if self.store is None:
            self.ai_state.set("设置不可用")
            return
        has_key = self.store.has_key
        enabled = bool(self.store.data.get("ai_enabled"))
        model = self.store.data.get("model", "—")
        model = model if len(model) <= 18 else model[:17] + "…"
        if has_key and enabled:
            self.ai_state.set(f"已启用 · {model}")
        elif has_key:
            self.ai_state.set("已配置 · 未启用")
        else:
            self.ai_state.set("未配置模型")

    def _open_ai_settings(self):
        if self.busy:
            return
        if self.store is None:
            messagebox.showerror("设置不可用", self._pending_error or "本机设置文件不可读。", parent=self)
            return
        dialog = AISettingsDialog(self, self.store)
        self.wait_window(dialog)
        self._cancel_chat_preview()
        self._sync_ai_state()

    # ---------- 输出 ----------

    def _export_report(self):
        if self.busy or not self.results or self.scan is None:
            return
        try:
            excel_source.verify(self.loaded_subject)
            workbook.validate_source_context(self.scan, self.results, self.rows)
        except ValueError as exc:
            messagebox.showerror("结果已失效", str(exc), parent=self)
            return
        path = filedialog.asksaveasfilename(title="导出复核报告", defaultextension=".csv",
                                            filetypes=[("CSV 报告", "*.csv")],
                                            initialfile="TB复核报告.csv")
        if not path:
            return
        subject = self._subject_label()
        unit = self.scan.unit if self.scan else "元"
        try:
            target = workbook.export_report(Path(path), self.results, subject=subject, unit=unit,
                                            warnings=self.scan.warnings if self.scan else ())
        except FileExistsError:
            messagebox.showerror("文件已存在", "目标文件已存在，请更换文件名。", parent=self)
            return
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc), parent=self)
            return
        self._log(f"复核报告已导出：{target}")
        self._audit("export_report", path=str(target), subject=subject, unit=unit,
                    fields=len(self.results), selected=sum(1 for r in self.results if r.selected))
        messagebox.showinfo("已导出", str(target), parent=self)

    def _subject_label(self):
        if self.loaded_subject is None:
            return ""
        return f"{self.loaded_subject.name} / {self.loaded_subject.year}-{self.loaded_subject.month:02d}"

    @property
    def prepared_by(self):
        return self.prepared_by_var.get().strip()

    @property
    def reviewed_by(self):
        return self.reviewed_by_var.get().strip()

    def _save_signers(self, _event=None):
        """工作台的编制人 / 复核人写回本机设置，导出底稿时自动带入抬头。"""
        if self.store is None:
            return
        if (self.store.data.get("prepared_by", "") == self.prepared_by
                and self.store.data.get("reviewed_by", "") == self.reviewed_by):
            return
        try:
            saved = self.store.save_signers(self.prepared_by, self.reviewed_by)
        except settings.SettingsError as exc:
            self._log("编制人 / 复核人未保存：" + str(exc), error=True)
            return
        if saved["prepared_by"] != self.prepared_by_var.get():
            self.prepared_by_var.set(saved["prepared_by"])
        if saved["reviewed_by"] != self.reviewed_by_var.get():
            self.reviewed_by_var.set(saved["reviewed_by"])

    def _write_excel(self):
        if self.busy or not self.results or self.scan is None:
            return
        selected = [result for result in self.results if result.selected]
        if not selected:
            messagebox.showwarning("尚未勾选", "请先勾选需要写入的字段。", parent=self)
            return
        suffix = self.scan.path.suffix
        path = filedialog.asksaveasfilename(title="另存为新的 Excel 文件", defaultextension=suffix,
                                            filetypes=[("Excel 工作簿", f"*{suffix}")],
                                            initialfile=f"{self.scan.path.stem}-已填列{suffix}")
        if not path:
            return
        hidden = len(selected) - sum(item.selected for _, item in self._visible_results())
        if hidden and not messagebox.askyesno(
                "筛选外还有已选字段", f"共勾选 {len(selected)} 项，其中 {hidden} 项不在当前列表。"
                "是否将全部已勾选字段写入副本？", parent=self.tb_review):
            return
        loaded_subject = self.loaded_subject
        issues = workbook.template_context_issues(self.scan, getattr(loaded_subject, "name", ""))
        if issues and not messagebox.askyesno("模板与账套不一致", "\n".join(issues) +
                                              "\n仍要按当前账套另存副本吗？", parent=self.tb_review):
            return
        scan, results, rows = deepcopy(self.scan), deepcopy(self.results), tuple(self.rows)
        subject = self._subject_label()
        self._async(f"正在写入 {len(selected)} 个字段（调用 Excel 重算并逐格校验）…",
                    lambda: workbook.write_results(scan, results, path, rows=rows, source_subject=loaded_subject),
                    lambda output: self._on_written(output, scan, results, subject), guard_context=False)

    def _on_written(self, output, scan, results, subject, *, notify=True):
        self._log(f"已另存：{output}")
        self._audit("write_excel", output=str(output), template=str(scan.path),
                    template_digest=scan.digest, subject=subject, unit=scan.unit,
                    cells=[{"cell": result.target.id,
                            "before": "公式" if result.target.is_formula else fmt_amount(result.target.value),
                            "after": str(result.amount), "overwrite": result.overwrite,
                            "sources": result.source_ids}
                           for result in results if result.selected])
        if notify:
            messagebox.showinfo("写入完成", str(output), parent=self)

    def _audit(self, event, **fields):
        if self.audit is None:
            self._log("审计日志不可用，本次操作未留痕。", error=True)
            return
        try:
            record = self.audit.append(event, **fields)
        except Exception as exc:
            self._log(f"审计日志写入失败：{exc}", error=True)
            messagebox.showerror("操作未完整留痕", "业务操作可能已完成，但审计日志写入失败。请保留输出和现场，核对日志后再继续。", parent=self)
            return
        ok, seq, reason = self.audit.verify()
        self._log(f"审计日志已记录（序号 {record['seq']}）：{self.audit.path}")
        if not ok:
            self._log(f"警告：日志链在序号 {seq} 处校验失败（{reason}），请立即核对", error=True)

    def _verify_audit(self):
        if self.audit is None:
            messagebox.showerror("不可用", "审计日志未初始化。", parent=self)
            return
        ok, seq, reason = self.audit.verify()
        total = len(self.audit.records())
        if ok:
            status = reason or "哈希链与本机末尾检查点均通过"
            messagebox.showinfo("审计日志校验", f"共 {total} 条记录：{status}。\n\n{self.audit.path}", parent=self)
        else:
            messagebox.showerror("审计日志校验", f"第 {seq} 条记录异常：{reason}\n\n{self.audit.path}\n"
                                             "请保留现场并人工核对，不要覆盖原文件。", parent=self)


class SourceDialog(tk.Toplevel):
    """人工指定来源：只能从已读取的科目中选择，金额由本地重新计算。"""

    def __init__(self, master, result, rows):
        super().__init__(master)
        self.title(f"人工指定来源 · {result.target.id}")
        self.transient(master)
        self.grab_set()
        theme.fit_window(self, 820, 480, min_width=560, min_height=320)
        self.result = None
        self.rows = list(rows)
        self.filtered = self.rows
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        tk.Label(self, text=f"{result.target.label} · {result.target.id} · "
                            f"{'期初' if result.target.period == 'opening' else '期末'}",
                 bg=BG, fg=SEC, font=(FONT, 9)).grid(row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 0))
        bar = ttk.Frame(self, padding=(PAD, 6, PAD, 0))
        bar.grid(row=1, column=0, sticky="ew")
        ttk.Label(bar, text="筛选").pack(side="left")
        self.keyword = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=self.keyword, width=32)
        entry.pack(side="left", padx=6)
        entry.bind("<KeyRelease>", lambda _event: self._filter())

        frame = ttk.Frame(self, padding=(PAD, 6, PAD, 0))
        frame.grid(row=2, column=0, sticky="nsew")
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        self.listbox = tk.Listbox(frame, selectmode="extended", font=(FONT, 9), activestyle="none",
                                  relief="flat", highlightthickness=1, highlightbackground=BORDER,
                                  selectbackground=ACC_SOFT, selectforeground=TX, borderwidth=0)
        self.listbox.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.listbox.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.listbox.configure(yscrollcommand=scroll.set)

        actions = ttk.Frame(self, padding=PAD)
        actions.grid(row=3, column=0, sticky="ew")
        ttk.Button(actions, text="确定使用所选来源", style="Accent.TButton",
                   command=self._ok).pack(side="right")
        ttk.Button(actions, text="取消", command=self.destroy).pack(side="right", padx=8)
        self._filter()

    def _filter(self):
        keyword = self.keyword.get().strip()
        if keyword:
            self.filtered = [row for row in self.rows
                             if keyword in row.code or keyword in row.name or keyword in (row.path or "")]
        else:
            self.filtered = self.rows
        self.listbox.delete(0, "end")
        for row in self.filtered:
            self.listbox.insert("end", f"{row.code}　{row.name}　[{row.path or row.name}]　"
                                       f"{row.direction}　期末 {fmt_amount(row.ending)}")

    def _ok(self):
        picked = [self.filtered[index] for index in self.listbox.curselection()]
        if not picked:
            messagebox.showinfo("未选择", "请至少选择一个来源科目。", parent=self)
            return
        self.result = picked
        self.destroy()



def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    App(splash=True).mainloop()


if __name__ == "__main__":
    main()
