"""工作台的企业 Excel 入口。预览不会更换当前账套。"""

import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from . import dialogs, excel_source, layout, theme


def _details(panel, headings, widths):
    holder = tk.Frame(panel, bg=theme.SURFACE)
    holder.pack(fill="both", expand=True)
    tree = ttk.Treeview(holder, columns=headings, show="headings", height=5)
    for label, width in zip(headings, widths):
        tree.heading(label, text=label)
        tree.column(label, width=width, minwidth=40, anchor="w" if label == "核算项目" else "e")
    theme.grid_tree(tree, holder, horizontal=True)
    return tree


def start_import(app):
    if app.busy or app.agent_running:
        return
    filters = [("Excel 工作簿", "*.xls *.xlsx")]
    balance = filedialog.askopenfilename(parent=app, title="1 / 2  选择全年末级科目余额表（含合计）",
                                         filetypes=filters)
    if not balance:
        return
    journal = filedialog.askopenfilename(parent=app, title="2 / 2  选择同一企业全年的已过账凭证序时簿",
                                         initialdir=str(Path(balance).parent), filetypes=filters)
    if not journal:
        return
    app._async("正在本地核对余额表、辅助核算和凭证…",
               lambda: excel_source.preview(balance, journal), lambda source: Review(app, source))


def reopen(app):
    subject = app.loaded_subject
    if not app.busy and isinstance(subject, excel_source.ExcelSubject):
        app._async("正在复核企业 Excel 来源…", lambda: excel_source.reload_source(subject),
                   lambda source: Review(app, source, subject))


class Review(tk.Toplevel):
    def __init__(self, app, source, existing=None, on_loaded=None, *, choices=None):
        super().__init__(app)
        self.withdraw()
        self.app = app
        self.revision = app._context_revision
        self.source = source
        self.on_loaded = on_loaded
        self.transient(app)
        self.title("导入企业 Excel · 确认账套")
        self.configure(bg=theme.PAPER, padx=20, pady=16)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        self.bind("<Escape>", lambda _event: self.destroy())
        heading = tk.Label(self, text=f"{source.company}  ·  {source.year} 年度", bg=theme.PAPER,
                           fg=theme.INK, font=theme.font(16, weight="bold"), justify="left")
        heading.grid(row=0, column=0, sticky="w")
        theme.wrap_to_parent(heading, padding=48)
        count = sum(len(items) for items in source.auxiliary.values())
        single = len(source.fingerprints) == 1
        check = "仅余额表，未核对凭证" if single else f"分录 {len(source.entries)}    未匹配 {len(source.unmatched)}"
        info = f"末级科目 {len(source.accounts)}    辅助明细 {count}    {check}    ·    人民币元"
        tk.Label(self, text=info, bg=theme.PAPER, fg=theme.MUTED, font=theme.font(10)).grid(
            row=1, column=0, sticky="w", pady=(5, 10))
        files = "  /  ".join(Path(record[0]).name for record in source.fingerprints)
        file_label = tk.Label(self, text=files, bg=theme.PAPER, fg=theme.MUTED, justify="left")
        file_label.grid(row=2, column=0, sticky="w", pady=(0, 10))
        theme.wrap_to_parent(file_label, padding=48)
        tabs = ttk.Notebook(self)
        tabs.grid(row=3, column=0, sticky="nsew")
        host = layout.scroll_host(tabs, bg=theme.SURFACE)
        tabs.add(host, text="一级科目与方向")
        body = host.body
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        self.fields = {}
        suggestions = json.loads(existing.root_settings) if existing else choices or source.suggestions()
        for col, label in enumerate(("编码", "一级名称 · 空缺请补充", "自然方向", "类别", "明细示例")):
            tk.Label(body, text=label, bg=theme.SURFACE, fg=theme.MUTED).grid(
                row=0, column=col, sticky="w", padx=8, pady=8)
        for index, code in enumerate(sorted(suggestions, key=lambda key: bool(suggestions[key][0])), 1):
            name, direction, profit = suggestions[code]
            title = tk.StringVar(self, name)
            side = tk.StringVar(self, direction)
            category = tk.StringVar(self, "损益" if profit else "非损益")
            self.fields[code] = (title, side, category)
            tk.Label(body, text=code, fg=theme.INK if name else theme.WARN, bg=theme.SURFACE).grid(
                row=index, column=0, padx=8)
            ttk.Entry(body, textvariable=title, width=14, state="readonly" if code in source.names else "normal").grid(
                row=index, column=1, sticky="ew", padx=5, pady=3)
            for col, variable, options in ((2, side, ("借", "贷")), (3, category, ("损益", "非损益"))):
                ttk.Combobox(body, textvariable=variable, values=options, state="readonly", width=6).grid(
                    row=index, column=col, padx=5)
            example = next(label for key, (label, _) in source.accounts.items() if key[:4] == code)
            tk.Label(body, text=example, bg=theme.SURFACE, fg=theme.MUTED, width=16, anchor="w").grid(
                row=index, column=4, padx=8)
        if count:
            details = tk.Frame(tabs, bg=theme.SURFACE)
            tabs.add(details, text=f"辅助明细 · {count}")
            columns = ("原行", "科目编码", "核算项目", "期初借", "期初贷", "本期借", "本期贷", "期末借", "期末贷")
            tree = _details(details, columns, (50, 105, 340, 110, 110, 110, 110, 110, 110))
            for code, records in source.auxiliary.items():
                for number, label, values in records:
                    amounts = (f"{values[offset]:,.2f}" for offset in (2, 3, 4, 5, 8, 9))
                    tree.insert("", "end", values=(number, code, label, *amounts))
        self.accept_unmatched = tk.BooleanVar(self, bool(existing))
        if source.unmatched:
            panel = tk.Frame(tabs, bg=theme.SURFACE, padx=12, pady=10)
            tabs.add(panel, text=f"未匹配凭证 · {len(source.unmatched)}")
            ttk.Checkbutton(panel, text="已复核：分科目借贷发生额分别抵消，仅保留在差异清单，不计入 TB 或抽凭。",
                            variable=self.accept_unmatched).pack(side="bottom", anchor="w", pady=10)
            columns = ("原行", "记账日期", "凭证号", "科目编码", "借方", "贷方")
            tree = _details(panel, columns, (50, 100, 90, 110, 100, 100))
            for item in source.unmatched:
                tree.insert("", "end", values=(item.line, item.date, item.voucher, item.code,
                                               f"{item.debit:,.2f}", f"{item.credit:,.2f}"))
        self.accept_scope = tk.BooleanVar(self, bool(existing))
        ttk.Checkbutton(self, variable=self.accept_scope,
                            text="已核对主体、年度、方向和类别，允许按末级汇总上级。").grid(
                            row=4, column=0, sticky="w", pady=(12, 8))
        actions = tk.Frame(self, bg=theme.PAPER)
        actions.grid(row=5, column=0, sticky="ew")
        ttk.Button(actions, text="确认导入", style="Accent.TButton", command=self.confirm).pack(side="right")
        ttk.Button(actions, text="取消", style="Quiet.TButton", command=self.destroy).pack(side="right", padx=6)
        tk.Label(actions, text="方向和类别为建议值 · 辅助项目不重复相加", bg=theme.PAPER,
                 fg=theme.MUTED).pack(side="left")
        theme.fit_window(self, 780, 620, min_width=610, min_height=400)
        self.deiconify()
        self.grab_set()

    def confirm(self):
        if self.app.busy or self.revision != self.app._context_revision:
            dialogs.showwarning("来源变化", "当前账套或设置已变化，请关闭后重新导入。", parent=self)
            return
        if not self.accept_scope.get():
            dialogs.showwarning("尚未确认", "请核对主体、年度和各科目的方向及类别。", parent=self)
            return
        choices = {code: (title.get().strip(), side.get(), category.get() == "损益")
                   for code, (title, side, category) in self.fields.items()}
        try:
            subject, rows = self.source.confirm(choices, accept_unmatched=self.accept_unmatched.get())
        except (ValueError, OSError) as exc:
            dialogs.showwarning("暂不能导入", str(exc), parent=self)
            return
        app = self.app
        if app.loaded_subject == subject:
            self.destroy()
            return
        if not self.on_loaded and app.scan is not None and not dialogs.askyesno(
                "更换来源", "导入会清除当前 TB 复核结果。是否继续？", parent=self):
            return
        self.destroy()
        if self.on_loaded:
            self.on_loaded((subject, rows))
        else:
            activate(app, self.source, subject, rows)


def activate(app, source, subject, rows):
    app.project_var.set("")
    app.project_full.set("")
    app.subject_full.set("")
    app.template_var.set("")
    app.period_var.set("both")
    app.unit_var.set("自动")
    if app.home_source.winfo_manager():
        app.home_select.invoke()
    app._on_ledger(rows, subject)
    app._log(f"企业 Excel 导入完成 · {len(source.entries)} 条分录，未匹配 {len(source.unmatched)} 条。"
             if subject.source_path else "全年余额表导入完成 · 尚未提供序时簿。")
