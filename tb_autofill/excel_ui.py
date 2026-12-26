"""工作台的企业 Excel 入口。预览不会更换当前账套。"""

from collections import Counter
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from . import ai, dialogs, excel_source, excel_suggestions, layout, settings, theme


def _details(panel, headings, widths):
    holder = tk.Frame(panel, bg=theme.SURFACE)
    holder.pack(fill="both", expand=True)
    tree = ttk.Treeview(holder, columns=headings, show="headings", height=5)
    for label, width in zip(headings, widths):
        tree.heading(label, text=label)
        tree.column(label, width=width, minwidth=40, anchor="w" if label in {"核算项目", "摘要", "科目名称"} else "e")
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
               lambda: excel_source.preview(balance, journal), lambda source: review_pair(app, source))


def annual_pair(app, source, template, loaded):
    """一次预览两阶段的范围。只有本次任务可复用同一个客户端。"""
    from . import agent_ui, ledger_chat

    revision = app._context_revision
    request = excel_suggestions.build_request(source)
    count = len(request["context"]["accounts"])
    files = "、".join(Path(item[0]).name for item in source.fingerprints)
    note = (f"{source.company} · {source.year} 年度\n{files}\n"
            f"我会匹配科目，核对 {len(source.entries)} 条分录，另存账面 TB 和分项目底稿，再回读复核。"
            "仅在有冲突、缺少依据或需排除分录时集中请你判断。")
    if template:
        note += f"另填「{Path(template).name}」副本的空白账面字段。"
    client = None
    local = getattr(app, "annual_local", False) is True
    trial = getattr(app, "annual_trial", False) is True
    if trial:
        note = (f"{source.company} · {source.year} 年度 · {len(source.entries)} 条分录\n{files}\n"
                "独立试算 TB 和整套底稿，疑点集中列出，不确认科目归属。")
    if not local and app.store and app.store.data.get("ai_enabled"):
        try:
            client = ai.DeepSeekClient.from_store(app.store)
        except (ai.AIError, settings.SettingsError):
            note += "模型连接不可用。"
    if getattr(app, "annual_deepseek", False) is True and not local and (
            not client or client.base_url.rstrip("/") not in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}):
        return ledger_chat._error(app, "请先在设置中连接 DeepSeek 官方接口，或明确选择本地试跑。")
    options = ["本地生成"]
    if client:
        options.insert(0, "智能核查并生成")
        note += (f"\n{client.base_url} · {client.model}\n"
                 f"发送 {count} 个待核编码、通用标签、候选名、方向、原名锁定及损益类别。"
                 + agent_ui._CHECK_SCOPE + "公司、文件路径、金额、凭证原文留在本机。")

    def start(reply):
        if reply not in options or revision != app._context_revision:
            return ledger_chat._error(app, "本次未授权或项目已变化，请重新发起。")
        chosen = client if reply == "智能核查并生成" else None
        if chosen:
            app._audit("annual_scope_approved", model=chosen.model, accounts=count)

        def ready(choices, origin):
            if revision != app._context_revision:
                return ledger_chat._error(app, "项目已变化，请重新发起。")
            if not excel_source.valid_fingerprint(source.fingerprints):
                return ledger_chat._error(app, "账表已变化，请重新读取并核对发送范围。")
            if trial:
                app.annual_requested = False
                missing = [k for k, v in choices.items() if not v[0]]
                if missing:
                    return ledger_chat._error(app, "以下科目缺少名称，请核对后再试跑：" + "、".join(missing))
                return agent_ui._annual_trial(app, source, choices, client=chosen, origin=origin)

            def resume(result):
                loaded(result, authorized=True, client=chosen)

            if source.unmatched or excel_suggestions.decisions(source, choices):
                return Review(app, source, on_loaded=resume, choices=choices, batch=origin, annual=True)
            app._async("正在核验来源…", lambda: source.confirm(choices), resume,
                       on_error=lambda exc: ledger_chat._error(app, exc))

        def fallback(_):
            ledger_chat._say(app, "模型匹配未通过，已用本地规则生成科目建议。")
            ready(excel_suggestions.local_choices(source), "本地建议")

        if chosen and count:
            return app._async("正在核对科目建议…", lambda: excel_suggestions.suggest(chosen, source, request),
                              lambda choices: ready(choices, "模型辅助匹配"), on_error=fallback)
        ready(excel_suggestions.local_choices(source), "本地建议")

    if local and not template:
        if not trial:
            ledger_chat._say(app, note)
        return start("本地生成")
    ledger_chat._ask(app, note, options, start)


def review_pair(app, source, on_loaded=None):
    """只在确认后发送待核科目的通用特征。AI 不可用时保留本地汇总。"""
    request = excel_suggestions.build_request(source)
    accounts = request["context"]["accounts"]
    if not accounts and not source.unmatched:
        return Review(app, source, on_loaded=on_loaded)
    revision = app._context_revision

    def show(choices, origin):
        if app._context_revision == revision:
            Review(app, source, on_loaded=on_loaded, choices=choices, batch=origin)

    def local(reason="本地建议"):
        show(excel_suggestions.local_choices(source), reason)

    if not accounts or not app.store or not app.store.data.get("ai_enabled"):
        return local()
    try:
        client = ai.DeepSeekClient.from_store(app.store)
    except (ai.AIError, settings.SettingsError):
        return local("模型连接不可用，已采用本地建议")
    send = dialogs.askyesno("智能核对一级科目", f"发送至 {client.base_url} · {client.model}\n\n"
                            f"待核的 {len(accounts)} 个一级编码、通用标签、候选名称、原名锁定状态、方向和损益类别。"
                            "不发送公司、文件名、金额、明细原文、辅助项目或凭证。\n\n"
                            "是否发送并生成整批建议？选「否」仅在本机匹配。", parent=app)
    if app._context_revision != revision:
        return
    if not send:
        return local()
    app._async("正在核对一级科目名称、方向和类别…",
               lambda: excel_suggestions.suggest(client, source, request),
               lambda choices: show(choices, "模型建议"),
               on_error=lambda _: local("模型建议未采用，已切换本地建议"))


def reopen(app):
    subject = app.loaded_subject
    if not app.busy and isinstance(subject, excel_source.ExcelSubject):
        app._async("正在复核企业 Excel 来源…", lambda: excel_source.reload_source(subject),
                   lambda source: Review(app, source, subject))


class Review(tk.Toplevel):
    def __init__(self, app, source, existing=None, on_loaded=None, *, choices=None, batch="", annual=False):
        super().__init__(app)
        self.withdraw()
        self.app = app
        self.revision = app._context_revision
        self.source = source
        self.batch = batch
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
        self.tabs = tabs = ttk.Notebook(self)
        tabs.grid(row=3, column=0, sticky="nsew")
        self.host = host = layout.scroll_host(tabs, bg=theme.SURFACE)
        suggestions = json.loads(existing.root_settings) if existing else choices or source.suggestions()
        pending = {code for code, (name, _, _) in suggestions.items()
                   if code not in source.names or excel_source.needs_review(code, name)}
        if annual:
            pending = set(excel_suggestions.decisions(source, suggestions))
        tabs.add(host, text=f"一级科目 · {len(suggestions)}" + (f"（请核对 {len(pending)}）" if pending else ""))
        body = host.body
        body.columnconfigure(0, weight=0)
        body.columnconfigure(1, weight=1)
        self.fields = {}
        self.entries = {}
        self.accept_scope = tk.BooleanVar(self, bool(existing))
        for col, label in enumerate(("编码", "一级名称 · 空缺请补充", "自然方向", "类别", "待核建议 / 明细示例")):
            tk.Label(body, text=label, bg=theme.SURFACE, fg=theme.MUTED).grid(
                row=0, column=col, sticky="w", padx=8, pady=8)
        for index, code in enumerate(sorted(suggestions, key=lambda k: (bool(suggestions[k][0]), k not in pending, k)), 1):
            name, direction, profit = suggestions[code]
            title = tk.StringVar(self, name)
            side = tk.StringVar(self, direction)
            category = tk.StringVar(self, "损益" if profit else "非损益")
            self.fields[code] = (title, side, category)
            for variable in self.fields[code]:
                variable.trace_add("write", lambda *_: self.accept_scope.set(False))
            tk.Label(body, text=code, fg=theme.WARN if code in pending else theme.INK, bg=theme.SURFACE).grid(
                row=index, column=0, padx=8)
            entry = ttk.Entry(body, textvariable=title, width=14, state="readonly" if code in source.names else "normal")
            entry.grid(row=index, column=1, sticky="ew", padx=5, pady=3)
            self.entries[code] = entry
            for col, variable, options in ((2, side, ("借", "贷")), (3, category, ("损益", "非损益"))):
                ttk.Combobox(body, textvariable=variable, values=options, state="readonly", width=6).grid(
                    row=index, column=col, padx=5)
            example = next(label for key, (label, _) in source.accounts.items() if key[:4] == code)
            hint = source.root_hint(code) if code not in source.names else ""
            detail = f"编码参考：{hint}\n{example}" if hint else example
            tk.Label(body, text=detail, bg=theme.SURFACE, fg=theme.MUTED, width=20, anchor="w", justify="left").grid(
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
        self.reviewed = set()
        if source.unmatched:
            self.unmatched_panel = panel = tk.Frame(tabs, bg=theme.SURFACE, padx=12, pady=10)
            tabs.add(panel, text=f"未匹配分录 · {len(source.unmatched)}")
            tk.Label(panel, text="余额表未列示以下科目，借贷发生额分别抵消。确认后仅保留在差异清单，不计入 TB 或抽凭。",
                     bg=theme.SURFACE, fg=theme.WARN, wraplength=500, justify="left").pack(anchor="w", pady=(0, 8))
            bar = tk.Frame(panel, bg=theme.SURFACE)
            bar.pack(side="bottom", fill="x", pady=(8, 0))
            self.progress = tk.StringVar(self, f"已复核 0 / {len(source.unmatched)}")
            tk.Label(bar, textvariable=self.progress, bg=theme.SURFACE).pack(side="left")
            ttk.Button(bar, text="确认 / 撤销本行（空格）", command=self._toggle_line).pack(side="right")
            columns = ("复核", "原行", "记账日期", "凭证号", "科目编码", "借方", "贷方", "科目名称", "摘要")
            self.differences = tree = _details(panel, columns, (60, 55, 100, 90, 100, 110, 110, 180, 300))
            tree.configure(selectmode="browse")
            tree.bind("<space>", self._toggle_line)
            for item in source.unmatched:
                tree.insert("", "end", iid=item.line, values=("待核", item.line, item.date, item.voucher, item.code,
                            f"{item.debit:,.2f}", f"{item.credit:,.2f}", source.names[item.code], item.summary))
            self._next_line()
            if not pending or (choices and not batch and all(name for name, _, _ in choices.values())):
                tabs.select(panel)
        action = "确认导入"
        if batch:
            action = "确认整批并导入"
            summary = f"{batch} · 确认主体、年度和 {len(pending)} 项待核设置后，按末级汇总。可直接修改上表。"
            if source.unmatched:
                counts = Counter(item.code for item in source.unmatched)
                codes = "、".join(f"{code}（{n} 条）" for code, n in counts.most_common(5))
                if len(counts) > 5:
                    codes += f" 等 {len(counts)} 个科目"
                summary += (f"\n{codes} 的借贷发生额各自抵消。仅保留在差异清单，不计入 TB 或抽凭。")
                action = f"排除 {len(source.unmatched)} 条并确认导入"
            if annual:
                action = "按上述范围生成草稿"
                summary = summary.replace("待核设置后，按末级汇总", "待判断科目后，自动生成并复核")
            warning = tk.Label(self, text=summary, bg=theme.WARN_SOFT, fg=theme.WARN, justify="left",
                               anchor="w", padx=10, pady=6)
            warning.grid(row=4, column=0, sticky="ew", pady=(8, 6))
            theme.wrap_to_parent(warning, padding=74)
        else:
            ttk.Checkbutton(self, variable=self.accept_scope,
                            text="已核对主体、年度、方向和类别，允许按末级汇总上级。").grid(
                                row=4, column=0, sticky="w", pady=(12, 8))
        actions = tk.Frame(self, bg=theme.PAPER)
        actions.grid(row=5, column=0, sticky="ew")
        ttk.Button(actions, text=action, style="Accent.TButton", command=self.confirm).pack(side="right")
        ttk.Button(actions, text="取消", style="Quiet.TButton", command=self.destroy).pack(side="right", padx=6)
        ttk.Button(actions, text="另存核对清单", command=self.export_review).pack(side="left", padx=(0, 8))
        tk.Label(actions, text="方向和类别为建议值 · 辅助项目不重复相加", bg=theme.PAPER,
                 fg=theme.MUTED).pack(side="left")
        theme.fit_window(self, 940, 660, min_width=610, min_height=400)
        self.deiconify()
        self.grab_set()

    def export_review(self):
        path = filedialog.asksaveasfilename(parent=self, title="另存核对清单", defaultextension=".html",
                                            filetypes=[("HTML 文件", "*.html")],
                                            initialfile=f"账表核对清单-{self.source.year}.html")
        if not path:
            return
        try:
            self.source.export_review(path)
        except (ValueError, OSError) as exc:
            dialogs.showwarning("无法另存核对清单", str(exc), parent=self)
            return
        dialogs.showinfo("已保存核对清单", f"本次仅保存清单，未导入账套。\n{path}", parent=self)

    def _next_line(self):
        tree = self.differences
        for item in self.source.unmatched:
            if item.line not in self.reviewed:
                tree.selection_set(item.line)
                tree.focus(item.line)
                tree.see(item.line)
                return

    def _toggle_line(self, event=None):
        tree = self.differences
        if not tree.selection():
            return "break"
        line = tree.selection()[0]
        if line in self.reviewed:
            self.reviewed.remove(line)
            tree.set(line, "复核", "待核")
        else:
            self.reviewed.add(line)
            tree.set(line, "复核", "已复核")
        self.progress.set(f"已复核 {len(self.reviewed)} / {len(self.source.unmatched)}")
        return "break"

    def confirm(self):
        if self.app.busy or self.revision != self.app._context_revision:
            dialogs.showwarning("来源变化", "当前账套或设置已变化，请关闭后重新导入。", parent=self)
            return
        for code, (title, _, _) in self.fields.items():
            if not title.get().strip():
                self.tabs.select(self.host)
                self.entries[code].focus_set()
                self.host.reveal(self.entries[code])
                dialogs.showwarning("缺少一级名称", f"请核对并补充 {code} 的一级科目名称。", parent=self)
                return
        if (self.reviewed or not self.batch) and len(self.reviewed) != len(self.source.unmatched):
            self.tabs.select(self.unmatched_panel)
            self._next_line()
            self.differences.focus_set()
            dialogs.showwarning("尚有未复核分录", "请逐笔核对未匹配分录，确认仅保留在差异清单。", parent=self)
            return
        if not self.batch and not self.accept_scope.get():
            dialogs.showwarning("尚未确认", "请核对主体、年度和各科目的方向及类别。", parent=self)
            return
        choices = {code: (title.get().strip(), side.get(), category.get() == "损益")
                   for code, (title, side, category) in self.fields.items()}
        try:
            subject, rows = self.source.confirm(choices, accept_unmatched=bool(self.batch or self.reviewed))
        except (ValueError, OSError) as exc:
            dialogs.showwarning("暂不能导入", str(exc), parent=self)
            return
        app = self.app
        if app.loaded_subject == subject and not self.on_loaded:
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
