"""Attesta workspace pages.

One rule for every page: show the state, the next action, and the result.
No slogans, no duplicated headings, no explanatory paragraphs; amounts stay local.
"""

import threading
import weakref
import tkinter as tk
from decimal import Decimal
from pathlib import Path
from tkinter import filedialog, ttk

from . import APP_NAME, audit_index, brand, dialogs as messagebox, excel_source, excel_ui, theme, workflow

BG, INK, MUTED = theme.PAPER, theme.INK, theme.MUTED
NAV, ACCENT = theme.RAIL, theme.ACCENT
PAGES = {"agent": "对话", "papers": "账套数据", "security": "设置"}


class ScrollArea(tk.Frame):
    """竖向滚动容器：内容高于可视区时可滚动，避免小屏把下文裁掉。"""

    def __init__(self, parent, *, bg=BG, height=260):
        super().__init__(parent, bg=bg)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0, height=height)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.scroll.grid(row=0, column=1, sticky="ns")
        self.scroll.grid_remove()
        self.canvas.configure(yscrollcommand=self._sync_scroll)
        self.body = tk.Frame(self.canvas, bg=bg)
        self.body.columnconfigure(0, weight=1)
        self._window = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        self._wheel_bound = weakref.WeakSet()

    def set_height(self, height):
        self.canvas.configure(height=max(80, int(height)))

    def fit(self, available, *, ratio=0.62, low=150, high=520):
        """按内容与可用高度分配表单区高度：放得下就完整显示，否则滚动。

        low/high 是设计稿像素，按当前 DPI 折算。表单是主输入区，优先给足高度，
        但始终为结果表和底部操作栏保留约 320 设计像素，避免「读取科目余额」
        或「另存 Excel」被挤出可视区。
        """
        needed = self.body.winfo_reqheight()
        low, high = theme.px(self, low), theme.px(self, high)
        if available < theme.px(self, 560):
            ratio = min(ratio, 0.5)
        target = min(needed, available * ratio, max(low, available - theme.px(self, 320)))
        self.set_height(min(high, max(low, target)))

    def _sync_scroll(self, first, last):
        if float(first) <= 0.0 and float(last) >= 1.0:
            self.scroll.grid_remove()
        else:
            self.scroll.grid()
        self.scroll.set(first, last)

    def _fit_width(self, width=None):
        width = width or self.canvas.winfo_width()
        if width > 1:
            self.canvas.itemconfigure(self._window, width=width)

    def _on_body(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._fit_width()
        self._bind_wheel()

    def _on_canvas(self, event):
        self._fit_width(event.width)

    def _bind_wheel(self):
        """只给本容器内的控件绑滚轮。

        不能用 bind_all：指针划到子控件会触发 Leave，解绑时把主页面
        的滚轮一并清掉，之后整页都滚不动。
        """
        targets, stack = [self.canvas, self.body], [self.body]
        while stack:
            widget = stack.pop()
            try:
                stack.extend(widget.winfo_children())
            except tk.TclError:
                continue
            targets.append(widget)
        for widget in targets:
            if widget in self._wheel_bound:
                continue
            try:
                widget.bind("<MouseWheel>", self._wheel, add="+")
            except tk.TclError:
                continue
            self._wheel_bound.add(widget)

    def _wheel(self, event):
        if self.body.winfo_reqheight() <= self.canvas.winfo_height():
            return None
        step = -1 * int(event.delta / 120 or -1)
        self.canvas.yview_scroll(step, "units")
        return "break"


def scroll_page(app, key):
    """静态页面统一放进滚动容器，返回可直接放置内容的 body。"""
    holder = app.pages[key]
    holder.rowconfigure(0, weight=1)
    holder.columnconfigure(0, weight=1)
    area = ScrollArea(holder, bg=BG, height=520)
    area.grid(row=0, column=0, sticky="nsew")
    app.page_scrolls[key] = area
    return area.body


class NavItem(tk.Canvas):
    """导航项：线性图标 + 文字；选中与悬停用圆角浅底，不用侧边竖线。"""

    def __init__(self, parent, key, title, command):
        super().__init__(parent, bg=theme.RAIL, width=1, height=theme.px(parent, 34 if key == "recent" else 37), bd=0,
                         highlightthickness=0, cursor="hand2", takefocus=1)
        self.key, self._title, self._command = key, title, command
        self._active, self._hover, self._badge = False, False, ""
        self.bind("<Configure>", lambda _event: self._paint())
        self.bind("<Button-1>", lambda _event: self.invoke())
        self.bind("<Return>", lambda _event: self._command())
        self.bind("<space>", lambda _event: self._command())
        self.bind("<FocusIn>", lambda _event: self._paint())
        self.bind("<FocusOut>", lambda _event: self._paint())
        self.bind("<Enter>", self._enter, add="+")
        self.bind("<Leave>", self._leave, add="+")

    def invoke(self):
        return self._command()

    def _enter(self, _event=None):
        self._hover = True
        self._paint()

    def _leave(self, _event=None):
        self._hover = False
        self._paint()

    def set_active(self, active):
        self._active = bool(active)
        self._paint()

    def set_badge(self, text=""):
        self._badge = str(text or "")
        self._paint()

    def _paint(self):
        self.delete("all")
        width, height = max(1, self.winfo_width()), max(1, self.winfo_height())
        focus = self.focus_get() is self
        if self._active or self._hover or focus:
            theme.rounded_rect(self, 1, 1, width - 1, height - 1, theme.px(self, 16),
                               fill=theme.RAIL_ACTIVE if self._active else theme.RAIL_HOVER,
                               outline=theme.MUTED if focus else "")
        ink = theme.INK if self._active else theme.INK_SOFT
        recent = self.key == "recent"
        if not recent:
            size = theme.px(self, 17)
            if self.key == "plus":
                x, r = theme.px(self, 20), theme.px(self, 9)
                self.create_oval(x-r, height/2-r, x+r, height/2+r, fill=theme.INK, outline="")
                size = theme.px(self, 14)
                theme.draw_icon(self, self.key, x-size/2, (height-size)/2, size, theme.SURFACE)
            else:
                theme.draw_icon(self, self.key, theme.px(self, 12), (height-size)/2, size, ink)
        self.create_text(theme.px(self, 12 if recent else 39), height / 2, text=self._title,
                         anchor="w", fill=ink, font=theme.font(10, weight="bold" if self.key == "plus" else "normal"))
        if self._badge:
            self.create_text(width - theme.px(self, 12), height / 2, text=self._badge, anchor="e",
                             fill=theme.WARN, font=(theme.FAMILY["mono"], 8))


def recent_item(rail, title, command, active):
    item = NavItem(rail, "recent", title, command)
    item.set_active(active)
    return item


def build_shell(app):
    """品牌栏 + 内容区。主导航仅保留对话和账套数据。"""
    theme.install(app)
    app.columnconfigure(1, weight=1)
    app.rowconfigure(0, weight=1)
    # 导航宽度随 DPI 折算；分隔线用 1px 网格列，不再用绝对坐标 place(207)，
    # 否则缩放后线会脱离导航边缘。
    rail_width = theme.px(app, 208)
    sidebar = tk.Frame(app, bg=NAV, width=rail_width)
    app.conversation_rail = sidebar
    sidebar.grid(row=0, column=0, sticky="ns")
    sidebar.pack_propagate(False)
    divider = tk.Frame(app, bg=theme.HAIRLINE, width=1)
    divider.grid(row=0, column=0, sticky="nse")

    def toggle_sidebar():
        if sidebar.winfo_manager():
            sidebar.grid_remove()
            divider.grid_remove()
        else:
            sidebar.grid()
            divider.grid()

    app.toggle_sidebar = toggle_sidebar

    brand_row = tk.Frame(sidebar, bg=NAV)
    brand_row.pack(fill="x", padx=theme.px(app, 16), pady=(22, 24))
    tk.Label(brand_row, image=app.brand_small, bg=NAV, bd=0).pack(side="left")
    tk.Label(brand_row, text=APP_NAME, bg=NAV, fg=theme.INK,
             font=(theme.FAMILY["latin"], 16, "bold")).pack(side="left", padx=(9, 0))

    def new_dialog():
        from . import agent_ui
        navigate(app, "agent")
        agent_ui._clear(app)
        app.agent_input.focus_set()

    NavItem(sidebar, "plus", "新对话", new_dialog).pack(fill="x", padx=theme.px(app, 10), pady=1)
    app.nav_buttons = {}
    app.nav_rows = {}
    app.active_page = "agent"
    for key, title in PAGES.items():
        if key == "security":
            continue
        item = NavItem(sidebar, key, title, lambda key=key: navigate(app, key))
        item.pack(fill="x", padx=theme.px(app, 10), pady=1)
        app.nav_buttons[key] = item
        app.nav_rows[key] = item

    footer = tk.Frame(sidebar, bg=NAV)
    footer.pack(side="bottom", fill="x", padx=theme.px(app, 10), pady=(0, 12))
    settings_item = NavItem(footer, "security", PAGES["security"], lambda: navigate(app, "security"))
    settings_item.pack(fill="x", pady=(0, 6))
    app.nav_buttons["security"] = settings_item
    app.nav_rows["security"] = settings_item

    recent = ScrollArea(sidebar, bg=NAV, height=1)
    recent.pack(fill="both", expand=True, padx=theme.px(app, 10), pady=(26, 8))
    app.recent_chats = recent.body
    app.content = tk.Frame(app, bg=BG)
    app.content.grid(row=0, column=1, sticky="nsew")
    app.content.columnconfigure(0, weight=1)
    app.content.rowconfigure(1, weight=1)
    app.page_title = tk.StringVar(value=PAGES["agent"])
    app.page_context = tk.StringVar(value="尚未读取账套")
    app.header_stats = tk.StringVar(value="")
    host = tk.Frame(app.content, bg=BG)
    host.grid(row=1, column=0, sticky="nsew")
    host.columnconfigure(0, weight=1)
    host.rowconfigure(0, weight=1)
    app.pages = {key: tk.Frame(host, bg=BG) for key in PAGES}
    for page in app.pages.values():
        page.grid(row=0, column=0, sticky="nsew")
        page.columnconfigure(0, weight=1)
    app.page_scrolls = {}


def build_pages(app):
    app.review_status = tk.StringVar(value="")
    from . import agent_ui
    agent_ui.build(app)
    _build_papers(app)
    _build_settings(app)
    refresh_context(app)


def _build_papers(app):
    """账套浏览：科目余额表下钻序时账；报表项目制作保留在弹窗与审计对话。"""
    page = app.pages["papers"]
    page.columnconfigure(0, weight=1)
    page.rowconfigure(2, weight=3)
    page.rowconfigure(3, weight=2)
    actions = tk.Frame(page, bg=BG)
    actions.grid(row=0, column=0, sticky="ew", padx=32, pady=(8, 0))
    from . import agent_ui, evidence_ui, ledger_chat
    theme.Action(actions, "添加文件", lambda: ledger_chat.browse(app), icon="plus", primary=True).pack(side="left")
    theme.Action(actions, "查找鼎信诺", lambda: ledger_chat.discover(app),
                 icon="folder").pack(side="left", padx=(8, 0))
    app.home_import_review = ttk.Button(actions, text="复核导入", style="Quiet.TButton",
                                        command=lambda: excel_ui.reopen(app))
    more = ttk.Menubutton(actions, text="更多", width=5, style="Ledger.TMenubutton")
    ttk.Style(app).configure("Ledger.TMenubutton", background=BG, foreground=INK, borderwidth=0,
                              relief="flat", padding=(10, 6), font=theme.font(10))
    menu = tk.Menu(more, tearoff=False, font=theme.font(11))
    menu.add_command(label="本地核对 TB", command=lambda: agent_ui._open_tb_template(app, local_review=True))
    menu.add_command(label="在对话中制作底稿", command=lambda: _start_paper_chat(app))
    menu.add_command(label="报表项目底稿", command=app._draft_paper)
    menu.add_command(label="项目资料", command=lambda: evidence_ui.open_project(app))
    menu.add_command(label="复核附注", command=lambda: app._agent_review("附注"))
    menu.add_command(label="复核报告", command=lambda: app._agent_review("报告"))
    menu.add_command(label="查看准备清单", command=lambda: _build_report(app))
    menu.add_command(label="更换资料目录", command=lambda: evidence_ui.open_project(app, choose_directory=True))
    menu.add_command(label="选择待复核底稿", command=lambda: app._attach_review_document("底稿"))
    menu.add_command(label="复核底稿文字", command=lambda: app._agent_review("底稿"))
    more.configure(menu=menu)
    more.pack(side="right")
    status = tk.Label(page, textvariable=app.review_status, bg=BG, fg=theme.MUTED,
                      font=theme.font(11), anchor="w", justify="left",
                      wraplength=820)
    status.grid(row=1, column=0, sticky="ew", padx=32, pady=(8, 0))
    theme.wrap_to_parent(status, padding=64)
    app.review_note = status
    app.intake_status = tk.StringVar(master=app, value="")
    intake = app.intake_note = ttk.Label(page, textvariable=app.intake_status, wraplength=820)
    intake.grid(row=4, column=0, sticky="nw", padx=32, pady=(8, 0))
    theme.wrap_to_parent(intake, padding=64)
    for var, widget in ((app.intake_status, intake), (app.review_status, status)):
        widget.grid_remove()
        var.trace_add("write", lambda *_, var=var, widget=widget: widget.grid() if var.get() else widget.grid_remove())
    app.account_reports = {}


def _build_account_tables(app):
    """保留常驻的来源状态与菜单，首次导入或进入账套页时再创建两张明细表。"""
    page = app.pages["papers"]
    accounts = theme.RoundCard(page, pad=0)
    accounts.grid(row=2, column=0, sticky="nsew", padx=32, pady=(10, 0))
    head = tk.Frame(accounts.body, bg=theme.SURFACE)
    head.pack(fill="x", padx=16, pady=(12, 8))
    tk.Label(head, text="科目余额表", bg=theme.SURFACE, fg=INK,
             font=theme.font(12, weight="bold")).pack(side="left")
    app.accounts_summary = tk.StringVar(value="尚未读取账套")
    tk.Label(head, textvariable=app.accounts_summary, bg=theme.SURFACE, fg=MUTED,
             font=theme.font(10)).pack(side="left", padx=12)
    search = tk.Frame(head, bg=theme.SURFACE)
    search.pack(side="right")
    app.account_query = tk.StringVar()
    app.account_query.trace_add("write", lambda *_args: _filter_accounts(app))
    entry = ttk.Entry(search, textvariable=app.account_query, width=18)
    tk.Label(search, text="搜索", bg=theme.SURFACE, fg=MUTED,
             font=theme.font(11)).pack(side="left", padx=(0, 8))
    entry.pack(side="left", fill="x", expand=True)
    entry.bind("<Escape>", lambda _event: app.account_query.set(""))
    holder = tk.Frame(accounts.body, bg=theme.SURFACE)
    holder.pack(fill="both", expand=True, padx=8, pady=(0, 10))
    columns = ("name", "direction", "report", "opening", "debit", "credit", "ending")
    widths = {"name": 112, "direction": 48, "opening": 92, "debit": 92,
              "credit": 92, "ending": 92, "report": 106}
    app.accounts_tree = ttk.Treeview(holder, columns=columns, show="tree headings", height=2,
                                     displaycolumns=("name", "report", "ending", "opening", "debit", "credit", "direction"),
                                     selectmode="browse")
    app.accounts_tree.heading("#0", text="科目编码", anchor="w")
    app.accounts_tree.column("#0", width=theme.px(app, 98), minwidth=90, anchor="w", stretch=False)
    for key, title, anchor in (("name", "科目名称", "w"), ("report", "建议报表项目", "w"), ("direction", "方向", "w"),
                               ("opening", "期初余额", "e"), ("debit", "本期借方", "e"),
                               ("credit", "本期贷方", "e"), ("ending", "期末余额", "e")):
        app.accounts_tree.heading(key, text=title, anchor=anchor)
        app.accounts_tree.column(key, width=theme.px(app, widths[key]), minwidth=60,
                                 anchor=anchor, stretch=key != "direction")
    app.accounts_tree.tag_configure("odd", background=theme.SURFACE_ALT)
    theme.grid_tree(app.accounts_tree, holder, horizontal=True)
    app.accounts_tree.bind("<<TreeviewSelect>>", lambda _event: _on_account_select(app))
    empty = app.accounts_empty = tk.Frame(holder, bg=theme.SURFACE)
    mark = tk.Canvas(empty, width=42, height=42, highlightthickness=0, bg=theme.SURFACE)
    theme.draw_icon(mark, "papers", 4, 4, 34, theme.MUTED)
    mark.pack()
    app.accounts_empty_note = tk.Label(empty, bg=theme.SURFACE, fg=MUTED, font=theme.font(11))
    app.accounts_empty_note.pack(pady=(8, 0))

    journal = app.journal_card = theme.RoundCard(page, pad=0)
    journal.grid(row=3, column=0, sticky="nsew", padx=32, pady=(10, 12))
    head = tk.Frame(journal.body, bg=theme.SURFACE)
    head.pack(fill="x", padx=16, pady=(12, 2))
    app.journal_title = tk.StringVar(value="序时账")
    tk.Label(head, textvariable=app.journal_title, bg=theme.SURFACE, fg=INK,
             font=theme.font(11, weight="bold")).pack(side="left")
    app.journal_summary = tk.StringVar(value="")
    tk.Label(head, textvariable=app.journal_summary, bg=theme.SURFACE, fg=MUTED,
             font=theme.font(11)).pack(side="right")
    app.journal_status = tk.StringVar(value="选择上方科目查看序时账")
    note = tk.Label(journal.body, textvariable=app.journal_status, bg=theme.SURFACE,
                    fg=theme.MUTED, font=theme.font(11), anchor="w", justify="left")
    note.pack(fill="x", padx=16, pady=(0, 4))
    theme.wrap_to_parent(note, padding=32)
    holder = tk.Frame(journal.body, bg=theme.SURFACE)
    holder.pack(fill="both", expand=True, padx=8, pady=(0, 10))
    columns = ("month", "date", "voucher", "code", "summary", "contra", "debit", "credit")
    widths = {"month": 48, "date": 98, "voucher": 70, "code": 88, "summary": 138,
              "contra": 96, "debit": 90, "credit": 90}
    app.journal_tree = ttk.Treeview(holder, columns=columns, show="headings", height=1,
                                    displaycolumns=("date", "voucher", "debit", "credit", "summary", "contra", "code", "month"),
                                    selectmode="browse")
    for key, title, anchor in (("month", "月份", "w"), ("date", "日期", "w"),
                               ("voucher", "凭证号", "w"), ("code", "科目", "w"),
                               ("summary", "摘要", "w"), ("contra", "对方科目", "w"),
                               ("debit", "借方", "e"), ("credit", "贷方", "e")):
        app.journal_tree.heading(key, text=title, anchor=anchor)
        app.journal_tree.column(key, width=theme.px(app, widths[key]), minwidth=50,
                                anchor=anchor, stretch=key not in {"date", "month"})
    app.journal_tree.tag_configure("odd", background=theme.SURFACE_ALT)
    theme.grid_tree(app.journal_tree, holder, horizontal=True)

    app._account_rows = []
    app._account_by_iid = {}
    app._accounts_signature = None
    app._journal_cache = {}
    app._journal_loading = False
    app._journal_pending = None
    app._journal_job = None

def _start_paper_chat(app):
    from . import agent_ui

    navigate(app, "agent")
    if not app.rows or app.loaded_subject is None:
        return
    if not app.agent_input.get("1.0", "end-1c").strip():
        agent_ui.suggest(app, "制作底稿")


def _amount_text(value):
    if value is None:
        return ""
    try:
        return f"{Decimal(value):,.2f}"
    except (ValueError, ArithmeticError):
        return str(value)


def _account_values(row, reports):
    return (row.name, row.direction, reports.get(row.code, ""), _amount_text(row.opening), _amount_text(row.debit),
            _amount_text(row.credit), _amount_text(row.ending))


def _parent_code(code, codes):
    """按编码前缀找最近上级；适配「1002 / 100201」这类鼎信诺层级。"""
    for cut in range(len(code) - 1, 0, -1):
        if code[:cut] in codes:
            return code[:cut]
    return ""


def _clear_journal(app):
    tree = getattr(app, "journal_tree", None)
    if tree is not None:
        tree.delete(*tree.get_children())
    if hasattr(app, "journal_title"):
        app.journal_title.set("序时账")
    if hasattr(app, "journal_summary"):
        app.journal_summary.set("")
    if hasattr(app, "journal_status"):
        subject = getattr(app, "loaded_subject", None)
        app.journal_status.set("仅有余额表。拖入同年度凭证序时簿后可查看凭证。"
                               if isinstance(subject, excel_source.ExcelSubject) and not subject.source_path
                               else "选择上方科目查看序时账")


def _fill_accounts(app):
    tree = getattr(app, "accounts_tree", None)
    if tree is None:
        return
    tree.delete(*tree.get_children())
    app._account_by_iid = {}
    rows = list(getattr(app, "_account_rows", ()) or ())
    reports = getattr(app, "account_reports", {})
    def show_empty(message=""):
        if hasattr(app, "accounts_empty"):
            if message:
                app.accounts_empty_note.configure(text=message)
                app.accounts_empty.place(relx=.5, rely=.56, anchor="center")
            else:
                app.accounts_empty.place_forget()

    show_empty()
    if not rows:
        show_empty("导入余额表后，可在这里浏览各级科目。" if not getattr(app, "loaded_subject", None) else "当前账套没有可显示的科目。")
        app.accounts_summary.set("尚未读取账套" if getattr(app, "loaded_subject", None) is None
                                 else "未读到科目")
        return
    query = app.account_query.get().strip().casefold() if hasattr(app, "account_query") else ""
    if query:
        matches = [row for row in rows
                   if query in row.code.casefold() or query in row.name.casefold()
                   or query in str(getattr(row, "path", "") or "").casefold()
                   or query in reports.get(row.code, "").casefold()]
        if not matches:
            show_empty("没有匹配的科目，按 Esc 清除搜索。")
        for index, row in enumerate(matches):
            iid = f"match-{index}"
            tree.insert("", "end", iid=iid, text=row.code, values=_account_values(row, reports),
                        tags=("odd",) if index % 2 else ())
            app._account_by_iid[iid] = row
        app.accounts_summary.set(f"{len(matches)} 个匹配 / 共 {len(rows)} 个科目")
        return
    codes = {row.code for row in rows if row.code}
    inserted = {}
    for index, row in enumerate(sorted(rows, key=lambda item: (item.code, item.level))):
        parent = inserted.get(_parent_code(row.code, codes))
        iid = f"row-{index}"
        tree.insert(parent or "", "end", iid=iid, text=row.code, values=_account_values(row, reports),
                    tags=("odd",) if index % 2 else ())
        inserted[row.code] = iid
        app._account_by_iid[iid] = row
    app.accounts_summary.set(f"{len(rows)} 个科目")


def _filter_accounts(app):
    """搜索条件变化后重排列表；旧选中行已消失，下方序时账一并清空。"""
    _clear_journal(app)
    _fill_accounts(app)


def _refresh_accounts(app):
    source = getattr(app, "rows", None)
    if not hasattr(app, "accounts_tree"):
        if not hasattr(app, "account_reports") or not source and getattr(app, "active_page", "") != "papers":
            return
        _build_account_tables(app)
    signature = (getattr(app, "_context_revision", 0), id(source), len(source or ()),
                 getattr(app, "loaded_subject", None))
    if getattr(app, "_accounts_signature", None) == signature:
        return
    same_ledger = getattr(app, "_accounts_signature", None) and app._accounts_signature[1:] == signature[1:]
    app._accounts_signature = signature
    app._account_rows = rows = list(source or ())
    if hasattr(app, "journal_card"):
        subject = app.loaded_subject
        has_journal = bool(rows) and not (isinstance(subject, excel_source.ExcelSubject) and not subject.source_path)
        app.pages["papers"].rowconfigure(3, weight=2 if has_journal else 0)
        if has_journal:
            app.journal_card.grid()
        else:
            app.journal_card.grid_remove()
    if not same_ledger:
        app.account_reports = {}
        library = audit_index.resolve_papers(getattr(app, "paper_library", ()))
        for row in rows:
            if row.level == 1:
                paper, _ = audit_index.resolve(row.code, row.name, library)
                by_name, _ = audit_index.resolve("", row.name, library)
                conflict = by_name and paper != by_name
                app.account_reports[row.code] = paper.name if paper and not conflict else "待确认"
    app._journal_cache = {}
    app._journal_pending = None
    job = getattr(app, "_journal_job", None)
    if job is not None:
        try:
            app.after_cancel(job)
        except (tk.TclError, AttributeError):
            pass
        app._journal_job = None
    _clear_journal(app)
    _fill_accounts(app)


def _on_account_select(app):
    tree = getattr(app, "accounts_tree", None)
    if tree is None:
        return
    selected = tree.selection()
    if not selected:
        return
    row = app._account_by_iid.get(selected[0])
    if row is None or (hasattr(app, "journal_card") and not app.journal_card.winfo_manager()):
        return
    job = getattr(app, "_journal_job", None)
    if job is not None:
        try:
            app.after_cancel(job)
        except (tk.TclError, AttributeError):
            pass
    app._journal_job = app.after(180, lambda: _queue_journal(app, row))


def _queue_journal(app, row):
    app._journal_job = None
    if getattr(app, "_journal_loading", False):
        app._journal_pending = row
        return
    _start_journal(app, row)


def _selection_code(app):
    tree = getattr(app, "accounts_tree", None)
    if tree is None:
        return ""
    selected = tree.selection()
    if not selected:
        return ""
    row = app._account_by_iid.get(selected[0])
    return row.code if row is not None else ""


def _start_journal(app, row):
    subject = getattr(app, "loaded_subject", None)
    if subject is None:
        app.journal_status.set("尚未读取账套，无法读取序时账。")
        return
    if isinstance(subject, excel_source.ExcelSubject) and not subject.source_path:
        _clear_journal(app)
        return
    revision = getattr(app, "_context_revision", 0)
    key = (revision, row.code)
    cached = app._journal_cache.get(key)
    if cached is not None and not isinstance(subject, excel_source.ExcelSubject):
        _show_journal(app, row, cached)
        return
    has_children = any(item.code.startswith(row.code) and item.code != row.code
                       for item in app._account_rows)
    app.journal_title.set(f"序时账 · {row.code} {row.name}" + ("（含下级）" if has_children else ""))
    app.journal_summary.set("")
    app.journal_status.set("正在读取序时账（只读副本）…")
    install = getattr(app, "install_var", None)
    try:
        install_path = install.get().strip() if install is not None else ""
    except tk.TclError:
        install_path = ""
    app._journal_loading = True

    def work():
        from . import dxn
        try:
            return dxn.read_journal(subject, row.code, install_path)
        except Exception as exc:  # 交给界面行内提示，避免读取失败弹窗打断浏览
            return exc

    def runner():
        value = work()
        app._post(lambda value=value: _journal_ready(app, key, row, value))

    threading.Thread(target=runner, daemon=True).start()


def _journal_ready(app, key, row, value):
    app._journal_loading = False
    if getattr(app, "_context_revision", 0) != key[0]:
        _clear_journal(app)
    elif isinstance(value, Exception):
        if _selection_code(app) == row.code:
            app.journal_summary.set("")
            app.journal_status.set(f"未能读取序时账：{value}")
        log = getattr(app, "_log", None)
        if log is not None:
            log(f"序时账读取失败（{row.code}）：{value}", error=True)
    else:
        app._journal_cache[key] = value
        if _selection_code(app) == row.code:
            _show_journal(app, row, value)
    pending, app._journal_pending = getattr(app, "_journal_pending", None), None
    if pending is not None and getattr(app, "_context_revision", 0) == key[0]:
        _start_journal(app, pending)


def _show_journal(app, row, journal):
    tree = getattr(app, "journal_tree", None)
    if tree is None:
        return
    tree.delete(*tree.get_children())
    for index, entry in enumerate(journal):
        tree.insert("", "end", values=(
            f"{entry.month}月", entry.date, entry.voucher, entry.code, entry.summary,
            entry.contra, _amount_text(entry.debit), _amount_text(entry.credit)),
            tags=("odd",) if index % 2 else ())
    count = len(journal)
    complete = bool(getattr(journal, "complete", True))
    from . import dxn

    limit = getattr(dxn, "JOURNAL_LIMIT", 2000)
    app.journal_summary.set(f"{count} 笔" + (" · 总体不完整" if not complete else ""))
    app.journal_status.set(
        f"只读副本；最多显示 {limit} 笔，当前 {count} 笔" +
        ("，总体不完整，请检查导入差异或读取上限。" if not complete else "。"))


def _build_report(app):
    page = tk.Toplevel(app)
    page.title("准备清单")
    page.configure(bg=BG)
    page.columnconfigure(0, weight=1)
    page.transient(app)
    card = theme.RoundCard(page, pad=0)
    card.grid(row=1, column=0, sticky="new", padx=32, pady=(16, 0))
    body = tk.Frame(card.body, bg=theme.SURFACE)
    body.pack(fill="both", expand=True, padx=12, pady=12)
    body.columnconfigure(0, weight=1)
    app.readiness_tree = ttk.Treeview(body, columns=("item", "status", "detail"),
                                      displaycolumns=("item", "status"), show="headings", height=8)
    for key, title, width in (("item", "审计环节", 300), ("status", "当前状态", 460)):
        app.readiness_tree.heading(key, text=title, anchor="w")
        app.readiness_tree.column(key, width=width, minwidth=80, stretch=True)
    theme.fit_columns(app.readiness_tree, {"item": 300, "status": 460})
    app.readiness_tree.grid(row=0, column=0, sticky="nsew")
    scroll = ttk.Scrollbar(body, orient="vertical", command=app.readiness_tree.yview)
    scroll.grid(row=0, column=1, sticky="ns", padx=(6, 0))
    app.readiness_tree.configure(yscrollcommand=scroll.set)
    app.readiness_tree.tag_configure("odd", background=theme.SURFACE_ALT)
    app.readiness_tree.bind("<Double-1>", lambda _e: _show_gap(app))
    app.readiness_tree.bind("<Return>", lambda _e: _show_gap(app))
    detail = tk.Label(card.body, bg=theme.SURFACE, fg=INK, anchor="w", justify="left",
                      font=theme.font(11), width=1)
    theme.wrap_to_parent(detail, padding=24)

    def show_detail(_event=None):
        selection = app.readiness_tree.selection()
        if selection:
            detail.configure(text=app.readiness_tree.set(selection[0], "detail"))
            detail.pack(before=body, fill="x", padx=12, pady=(12, 0))
        else:
            detail.pack_forget()

    app.readiness_tree.bind("<<TreeviewSelect>>", show_detail)
    actions = tk.Frame(page, bg=BG)
    actions.grid(row=0, column=0, sticky="ew", padx=32, pady=(8, 0))
    ttk.Button(actions, text="导出准备清单", style="Accent.TButton",
               command=lambda: _export_readiness(app)).pack(side="left")
    _refresh_report(app)
    theme.fit_window(page, 800, 540, fit_content=True)


def _build_settings(app):
    body = scroll_page(app, "security")
    page = tk.Frame(body, bg=BG)
    page.grid(row=0, column=0, sticky="ew")

    def align(event):
        margin = max(0, (event.width - theme.px(app, 800)) // 2)
        page.grid_configure(padx=margin)
        if app.active_page == "security":
            app.header_inner.pack_configure(padx=margin + 32)
    body.bind("<Configure>", align, add="+")
    page.columnconfigure(0, weight=1)
    box = theme.RoundCard(page, pad=0)
    box.grid(row=0, column=0, sticky="ew", padx=32, pady=(8, 0))

    def setting(title, description):
        if box.body.winfo_children():
            tk.Frame(box.body, bg=theme.HAIRLINE, height=1).pack(fill="x", padx=22)
        row = tk.Frame(box.body, bg=theme.SURFACE)
        row.pack(fill="x", padx=22, pady=theme.px(app, 16))
        row.columnconfigure(0, weight=1)
        tk.Label(row, text=title, bg=theme.SURFACE, fg=INK,
                 font=theme.font(11, weight="bold")).grid(row=0, column=0, sticky="w")
        detail = tk.Label(row, bg=theme.SURFACE, fg=MUTED, font=theme.font(10), anchor="w", justify="left")
        if isinstance(description, tk.StringVar):
            detail.configure(textvariable=description)
        else:
            detail.configure(text=description)
        detail.grid(row=1, column=0, sticky="ew", pady=(5, 0))
        detail.bind("<Configure>", lambda e: detail.configure(wraplength=max(100, e.width)))
        buttons = tk.Frame(row, bg=theme.SURFACE)
        buttons.grid(row=0, column=1, rowspan=2, sticky="e", padx=(12, 0))
        return buttons

    model = setting("对话模型", app.ai_state)
    theme.Action(model, "模型设置", app._open_ai_settings).pack(side="right")
    from . import taste_ui, memory_store
    preferences = setting("对话偏好", "通过盲选调整表达风格，或管理本机记忆。")
    theme.Action(preferences, "回答盲选", lambda: taste_ui.show(app)).pack(side="left", padx=(0, 8))
    theme.Action(preferences, "记忆与原文", lambda: memory_store.manage(app)).pack(side="left")
    buttons = setting("账套来源", "连接鼎信诺，或从 Excel 导入余额表。")
    logs = setting("操作记录", "查看运行过程与校验结果。")
    theme.Action(logs, "校验日志", app._verify_audit).pack(side="left", padx=8)
    theme.Action(logs, "运行日志", app._open_log).pack(side="left")
    about = setting("关于 " + APP_NAME, brand.FOOTER_TEXT)
    theme.Action(about, "版本信息", lambda: messagebox.showinfo(
        f"关于 {APP_NAME}", f"{brand.FOOTER_TEXT}\n\n{brand.DEVELOPMENT_CREDIT}", parent=app)).pack()
    manual = tk.Frame(page, bg=BG)
    manual.grid(row=1, column=0, sticky="ew", padx=32, pady=12)
    manual.columnconfigure(0, weight=1)

    def toggle():
        if app.home_source.winfo_manager():
            app.home_source.grid_remove()
        else:
            show_source()

    def show_source():
        app.home_source.grid()
        app.after_idle(lambda: app.page_scrolls["security"].canvas.yview_moveto(1))
        app.install_entry.focus_set()

    app.show_source = show_source
    app.home_select = theme.Action(buttons, "鼎信诺设置", toggle)
    app.home_select.pack(side="left")
    app.home_excel = theme.Action(buttons, "手动选表", lambda: excel_ui.start_import(app))
    app.home_excel.pack(side="left", padx=8)
    app._build_source(manual)


def _state(app):
    return workflow.readiness(app.rows, app.results, app.loaded_subject, app.scan, app.knowledge_refs)


def _refresh_report(app):
    for iid in app.readiness_tree.get_children():
        app.readiness_tree.delete(iid)
    for index, item in enumerate(_state(app)["checks"]):
        app.readiness_tree.insert("", "end", iid=str(index),
                                  values=(item["item"], item["status"], item["detail"]),
                                  tags=("odd",) if index % 2 else ())


def _show_gap(app):
    selected = app.readiness_tree.selection()
    if selected:
        item = _state(app)["checks"][int(selected[0])]
        messagebox.showinfo(item["item"], item["status"] + "\n\n" + item["detail"], parent=app)


def _export_readiness(app):
    if app.busy:
        return
    path = filedialog.asksaveasfilename(title="导出准备清单", defaultextension=".html",
                                      filetypes=[("准备清单", "*.html")],
                                      initialfile=f"{APP_NAME}-准备清单.html")
    if not path:
        return
    state = _state(app)
    try:
        output = workflow.export_readiness(path, state)
    except (OSError, ValueError) as exc:
        messagebox.showerror("无法导出", str(exc), parent=app)
        return
    app._audit("export_readiness", output=str(output),
               source_digest=state["source_digest"], ready_to_issue=False)
    messagebox.showinfo("准备清单已导出", str(output), parent=app)


def navigate(app, key):
    app.pages[key].tkraise()
    app.active_page = key
    app.page_title.set(PAGES[key])
    if key == "agent":
        app.page_header.grid_remove()
    else:
        app.page_header.grid()
        margin = max(0, (app.page_scrolls[key].body.winfo_width() - theme.px(app, 800)) // 2) if key == "security" else 0
        app.header_inner.pack_configure(padx=margin + 32)
        if key == "security":
            app.page_subtitle.grid_remove()
            app.page_stats.grid_remove()
        else:
            app.page_subtitle.grid()
            app.page_stats.grid()
    for name, button in app.nav_buttons.items():
        button.set_active(name == key)
    refresh_context(app)
    if key == "agent":
        app.agent_input.focus_set()


def context_meta(subject, template="") -> str:
    """首页第二行只放可核对的数据：期间、账套、模板文件。"""
    if subject is None:
        return ""
    parts = []
    year, month = getattr(subject, "year", None), getattr(subject, "month", None)
    if year and month:
        parts.append(f"{year}-{month:02d}")
    ledger = str(getattr(subject, "ledger_id", "") or "").strip()
    if isinstance(subject, excel_source.ExcelSubject):
        parts.append("企业 Excel · 全年")
    elif ledger:
        parts.append(f"账套 {ledger}")
    name = Path(str(template)).name if str(template).strip() else ""
    if name:
        parts.append(name)
    return " · ".join(parts)


def refresh_context(app):
    if not hasattr(app, "review_status"):
        return
    pending = sum(result.status not in {"matched", "protected"} for result in app.results)
    differences = sum(result.difference not in (None, 0) for result in app.results)
    subject = app._subject_label()
    if isinstance(app.loaded_subject, excel_source.ExcelSubject):
        subject += " · 余额表与序时簿" if app.loaded_subject.source_path else " · 仅余额表，未核对凭证"
    app.page_context.set(subject or "拖入科目余额表，或在对话中告诉我账套在哪里。")
    if hasattr(app, "home_read"):
        loaded = app.loaded_subject if app.rows else None
        if isinstance(loaded, excel_source.ExcelSubject):
            app.home_import_review.pack(side="left", padx=6)
        else:
            app.home_import_review.pack_forget()
        app.home_read.configure(text="重新读取" if loaded else "读取科目余额",
                                state="disabled" if app.busy or app.current_subject is None else "normal",
                                style="TButton" if loaded else "Accent.TButton")
    document = app.review_document
    app.review_status.set(
        (f"{document['role']}：{document['name']} · 最多发送 12000 字符"
         + ("（内容已截取）" if document["truncated"] else "")) if document else "")
    stats = getattr(app, "header_stats", None)
    if stats is not None:
        parts = []
        if app.results:
            parts += [f"待确认 {pending}", f"差异 {differences}"]
        stats.set("    ".join(parts))
    tiles = getattr(app, "stat_tiles", None)
    if tiles:
        accounts = len({row.code for row in app.rows if getattr(row, "code", "")})
        tiles["accounts"].update_value(accounts)
        tiles["pending"].update_value(pending, tone=theme.WARN if pending else theme.INK)
        tiles["differences"].update_value(differences, tone=theme.BAD if differences else theme.INK)
    _refresh_accounts(app)
    if hasattr(app, "agent_context_var"):
        from . import agent_ui
        agent_ui.refresh(app)
