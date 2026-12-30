"""审计 Agent 页面：任务配置、时间线、确认弹窗与产物列表。

界面只负责收集范围、启动工作线程、把运行时的确认请求转成 Tk 弹窗；金额、匹配和
文件写入仍由 ``agent_tools`` 调用现有本地模块完成。
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
from urllib.parse import urlsplit
from types import SimpleNamespace
from datetime import datetime
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk

from . import constitution, conversation, layered_memory, review_guard, task_eval, memory_store
from . import permissions, workspace_tools, extensions, taste, taste_ui
from . import agent as agent_module
from . import agent_checkpoints, agent_paths, agent_tools, ai, audit_index, brand, fields, layout, settings, theme, workspace
from . import dialogs as messagebox
from .models import ledger_digest

BG, CARD = theme.PAPER, theme.SURFACE
BORDER, TX, SEC = theme.HAIRLINE, theme.INK, theme.MUTED
ACC = theme.ACCENT


def _label(parent, text, *, fg=SEC, size=9, weight="normal", bg=CARD, wrap=0, width=0):
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=theme.font(size, weight=weight),
                    anchor="w", justify="left", wraplength=wrap or 0,
                    width=width or 0)


def _greeting(subject=None):
    """按当下时间说一声好，避免首页永远是同一句模板问候。"""
    hour = datetime.now().hour
    if hour < 5:
        lead = "夜深了"
    elif hour < 11:
        lead = "早上好"
    elif hour < 13:
        lead = "中午好"
    elif hour < 18:
        lead = "下午好"
    else:
        lead = "晚上好"
    return f"{lead}，今天先核对什么？" if subject else f"{lead}，今天想聊点什么？"


def _sync_send_state(app):
    """输入框为空时发送按钮保持克制的禁用态；有内容才亮起。"""
    button = getattr(app, "agent_start_btn", None)
    field = getattr(app, "agent_input", None)
    if button is None or field is None:
        return
    try:
        ready = bool(field.get("1.0", "end-1c").strip())
    except tk.TclError:
        return
    button.set_enabled(ready)


def _card(parent, title):
    outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
    outer.pack(fill="x", padx=30, pady=(14, 0))
    _label(outer, title, fg=TX, size=10, weight="bold").pack(anchor="w", padx=14, pady=(10, 4))
    body = tk.Frame(outer, bg=CARD)
    body.pack(fill="x", padx=14, pady=(0, 12))
    return outer, body


class _Choice(tk.Canvas):
    """Composer selector with a drawn chevron and a keyboard focus ring."""

    def __init__(self, parent, label, command, *, shield=False, muted=False):
        self.command, self.shield, self.muted = command, shield, muted
        super().__init__(parent, height=theme.px(parent, 32), bg=CARD, bd=0,
                         highlightthickness=0, cursor="hand2", takefocus=True)
        self.set_label(label)
        self.bind("<Enter>", lambda e: self.itemconfigure("pill", fill=theme.PAPER_DEEP))
        self.bind("<Leave>", lambda e: self.itemconfigure("pill", fill=theme.SURFACE_ALT))
        self.bind("<FocusIn>", lambda e: self.itemconfigure("pill", outline=theme.INK_SOFT))
        self.bind("<FocusOut>", lambda e: self.itemconfigure("pill", outline=BORDER))
        for key in ("<ButtonRelease-1>", "<Return>", "<space>", "<Down>"):
            self.bind(key, lambda e: self.invoke())

    def invoke(self):
        self.command()
        return "break"

    def set_label(self, label):
        self.label = label
        p = lambda n: theme.px(self, n)
        f = tkfont.Font(root=self, font=theme.font(10))
        x = p(33 if self.shield else 13)
        w, y = x + f.measure(label) + p(30), p(16)
        self.configure(width=w)
        self.delete("all")
        theme.rounded_rect(self, 1, 1, w-1, 2*y-1, y, fill=theme.SURFACE_ALT, outline=BORDER, tags="pill")
        if self.shield:
            self.create_line(*[p(i) for i in (18,9,24,11,24,16,22,20,18,23,14,20,12,16,12,11,18,9)],
                             fill=theme.INK_SOFT, width=1.5, joinstyle="round")
        self.create_text(x, y, anchor="w", text=label, font=theme.font(10),
                         fill=theme.MUTED if self.muted else TX)
        self.create_line(w-p(20), y-p(2), w-p(16), y+p(2), w-p(12), y-p(2),
                         fill=theme.INK_SOFT, width=1.5, capstyle="round", joinstyle="round")


def _popover(anchor, title, options, *, right=False):
    """Keep the menu inside the client area, including when the composer is at the bottom."""
    root = anchor.winfo_toplevel()
    old = getattr(root, "composer_menu", None)
    if old:
        old.destroy()
    p = lambda n: theme.px(root, n)
    width = min(p(275), root.winfo_width()-p(16))
    rows = []
    height = p(36)
    for name, hint, selected, action in options:
        size = p(50 if hint else 32)
        rows.append((height, size, name, hint, selected, action))
        height += size
    height += p(8)
    menu = root.composer_menu = tk.Canvas(root, bg=BG, bd=0, highlightthickness=0, takefocus=True)
    x = anchor.winfo_rootx() - root.winfo_rootx()
    if right:
        x += anchor.winfo_width() - width
    y = anchor.winfo_rooty() - root.winfo_rooty()
    if y + anchor.winfo_height() + height + p(12) > root.winfo_height() and y >= height + p(12):
        y -= height + p(6)
    else:
        y += anchor.winfo_height() + p(6)
    y = max(p(6), min(y, root.winfo_height()-height-p(6)))
    menu.place(x=max(p(6), min(x, root.winfo_width()-width-p(6))), y=y, width=width, height=height)
    menu.tk.call("raise", menu._w)
    theme.rounded_rect(menu, 1, 1, width-2, height-2, p(17), fill=CARD, outline=theme.HAIRLINE_STRONG)
    menu.create_text(p(18), p(19), text=title, font=theme.font(9), anchor="w", fill=SEC)
    active = next((i for i, row in enumerate(rows) if row[4]), 0)
    for i, (top, size, name, hint, selected, action) in enumerate(rows):
        theme.rounded_rect(menu, p(7), top, width-p(7), top+size, p(10),
                           fill=theme.PAPER_DEEP if active == i else CARD, outline="", tags=f"row{i}")
        menu.create_text(p(18), top + (p(15) if hint else size/2), text=name,
                         font=theme.font(10), fill=TX, anchor="w")
        if hint:
            menu.create_text(p(18), top+p(35), text=hint, font=theme.font(9), fill=SEC, anchor="w")
        if selected:
            mid = top + size/2
            menu.create_line(width-p(33), mid, width-p(29), mid+p(4), width-p(21), mid-p(5),
                             fill=TX, width=2, capstyle="round", joinstyle="round")

    def highlight(index):
        nonlocal active
        menu.itemconfigure(f"row{active}", fill=CARD)
        active = index % len(rows)
        menu.itemconfigure(f"row{active}", fill=theme.PAPER_DEEP)
        return "break"

    def close(event=None):
        menu.destroy()
        anchor.focus_set()
        return "break"

    def select(event=None):
        close()
        rows[active][-1]()
        return "break"

    def pointer(event):
        for i, (top, size, *_) in enumerate(rows):
            if top <= event.y < top+size:
                highlight(i)
                if event.type == tk.EventType.ButtonPress:
                    return select()
                menu.configure(cursor="hand2")
                return
        menu.configure(cursor="")

    def outside(event):
        if event.widget not in (menu, anchor):
            menu.destroy()

    binding = root.bind("<ButtonPress-1>", outside, add="+")
    def cleanup(event):
        root.unbind("<ButtonPress-1>", binding)
        root.composer_menu = None
    menu.bind("<Destroy>", cleanup)
    menu.bind("<FocusOut>", lambda e: menu.destroy())
    menu.bind("<Motion>", pointer)
    menu.bind("<ButtonPress-1>", pointer)
    menu.bind("<Escape>", close)
    menu.bind("<Down>", lambda e: highlight(active+1))
    menu.bind("<Up>", lambda e: highlight(active-1))
    menu.bind("<Return>", select)
    menu.bind("<space>", select)
    menu.focus_set()


def build(app):
    """对话式审计 Agent：中间对话，右侧本次任务与产物。"""
    page = app.pages["agent"]
    page.columnconfigure(0, weight=1)
    app.agent_events = []
    app.general_stream = None
    app.agent_result = None
    app.agent_running = False
    app.agent_runtime = None
    app.agent_context = None
    app.agent_project_artifacts = {}
    app.agent_paper_request = None
    app.agent_question_submit = None
    app.agent_context_var = tk.StringVar(value="尚未读取账套")
    app.agent_state_var = tk.StringVar(value="尚未开始")
    app.feedback_hook = getattr(app, "feedback_hook", None) or _feedback_attach

    main = tk.Frame(page, bg=BG)
    main.grid(row=1, column=0, sticky="nsew", padx=24, pady=(0, theme.px(app, 24)))
    page.rowconfigure(1, weight=1)
    main.columnconfigure(0, weight=1)
    main.rowconfigure(1, weight=1)
    controls = tk.Frame(page, bg=BG)
    controls.grid(row=0, column=0, sticky="ew", padx=18, pady=(12, 8))
    theme.Action(controls, "", app.toggle_sidebar, icon="panel", quiet=True).pack(side="left")
    app.chat_title = _label(controls, "", size=10, bg=BG)
    app.ledger_pending = None
    app.local_question = False
    app.agent_resume_btn = ttk.Button(controls, text="继续待办任务", style="Quiet.TButton",
                                      command=lambda: _pick_pending(app))
    details_btn = ttk.Button(controls, text="任务与文件", style="Quiet.TButton")
    details_btn.pack(side="right")
    app.bind("<Control-n>", lambda e: _clear(app), add="+")
    if not getattr(app, "conversation_rail", None):
        theme.Action(controls, "新对话", lambda: _clear(app), icon="plus", quiet=True).pack(side="right")
    app.chat_title.pack(side="left", padx=8)

    # ---- 对话 ----
    chat = tk.Frame(main, bg=BG)
    chat.grid(row=1, column=0, sticky="nsew")
    chat.rowconfigure(0, weight=1)
    chat.columnconfigure(0, weight=1)
    app.agent_chat = tk.Text(chat, state="disabled", wrap="char", relief="flat", borderwidth=0,
                             width=1, height=1, bg=BG, fg=TX, font=theme.font(10),
                             padx=4, pady=8, cursor="arrow", highlightthickness=0,
                             spacing1=2, spacing3=2)
    app.agent_chat.grid(row=0, column=0, sticky="nsew")
    app.agent_bubbles = []
    reply = theme.px(app, 38)
    reply_tags = ("agent", "agent_heading", "agent_list")

    previous_width = None

    def fit_bubbles(event):
        nonlocal previous_width
        width = event.width
        if width == previous_width:
            return
        previous_width = width
        right = max(theme.px(app, 16), width - reply - theme.px(app, 760))
        for tag in reply_tags:
            app.agent_chat.tag_configure(tag, rmargin=right)
        for spacer, holder in app.agent_bubbles:
            _align_bubble(app, spacer, holder)

    app.agent_chat.bind("<Configure>", fit_bubbles, add="+")
    for tag in reply_tags:
        app.agent_chat.tag_configure(tag, foreground=TX, font=theme.font(12),
                                     lmargin1=reply, lmargin2=reply,
                                     spacing2=theme.px(app, 4), spacing3=theme.px(app, 6))
    app.agent_chat.tag_configure("agent_heading", font=theme.font(13, weight="bold"),
                                 spacing1=theme.px(app, 12), spacing3=theme.px(app, 4))
    app.agent_chat.tag_configure("agent_list", lmargin1=reply + theme.px(app, 6),
                                 lmargin2=reply + theme.px(app, 22))
    app.agent_chat.tag_configure("agent_bold", font=theme.font(12, weight="bold"))
    app.agent_chat.tag_configure("sys", foreground=SEC, font=theme.font(11),
                                 lmargin1=reply, lmargin2=reply, spacing3=2)
    app.agent_chat.tag_configure("warning", foreground=theme.BAD, font=theme.font(11),
                                 lmargin1=reply, lmargin2=reply, spacing3=theme.px(app, 8))
    app.agent_chat.tag_configure("gap", font=(theme.FAMILY["body"], 4))
    app.agent_chat.tag_configure("delivery", lmargin1=reply, spacing1=theme.px(app, 6))
    app.agent_faces = {name: _avatar_photo(app, name) for name in brand.EXPRESSIONS}
    app.agent_avatar_photo = app.agent_faces["curious"]
    app.welcome_mark = _avatar_photo(app, "sleep" if datetime.now().hour < 5 else "curious", 56)
    app.agent_avatar_canvas = None
    app.agent_turn_avatar = None
    app.agent_scroll_idle = None

    def read_history(_event=None):
        if app.agent_scroll_idle is not None:
            app.after_cancel(app.agent_scroll_idle)
            app.agent_scroll_idle = None
        app.follow_trial = False

    def scroll_chat(*args):
        read_history()
        app.agent_chat.yview(*args)

    for event in ("<MouseWheel>", "<Button-1>", "<Prior>", "<Home>", "<Destroy>"):
        app.agent_chat.bind(event, read_history, add="+")
    scroll = ttk.Scrollbar(chat, orient="vertical", command=scroll_chat)
    scroll.grid(row=0, column=1, sticky="ns")
    def resume_follow():
        app.follow_trial = True
        _scroll_latest(app)

    latest = ttk.Button(chat, text="回到最新 ↓", style="Quiet.TButton", command=resume_follow)

    def sync_scroll(first, last):
        scroll.set(first, last)
        if float(last) < 1:
            latest.place(in_=app.agent_chat, relx=1, rely=1, anchor="se", x=-6, y=-6)
        else:
            latest.place_forget()
        if float(first) == 0 and float(last) == 1:
            scroll.grid_remove()
        else:
            scroll.grid()

    app.agent_chat.configure(yscrollcommand=sync_scroll)

    app.agent_welcome = tk.Frame(app.agent_chat, bg=BG)
    app.agent_greeting = tk.Label(app.agent_welcome, text="今天想聊点什么？", fg=TX, bg=BG,
                                  image=app.welcome_mark or "", compound="left", padx=theme.px(app, 10),
                                  font=theme.font(25, family="display"))
    app.agent_greeting.pack()
    app.agent_intro = _label(app.agent_welcome, "直接聊聊，选择办公目录，或者拖入科目余额表开始核对。", bg=BG, size=10)
    app.agent_intro.configure(justify="center")
    app.agent_intro.pack_forget()
    app.agent_shortcuts = tk.Frame(chat, bg=BG)
    chat.bind("<Configure>", lambda event: _fit_shortcuts(app, event.width), add="+")
    from . import ledger_chat
    app.ledger_actions = None
    _show_welcome(app)

    # 进度独占一行。长任务名不会挤掉停止按钮，翻看上文时也能看到当前步骤。
    activity = tk.Frame(chat, bg=BG)
    activity.grid(row=1, column=0, columnspan=2, sticky="ew", padx=theme.px(app, 8), pady=(6, 0))
    activity.grid_remove()
    activity.columnconfigure(1, weight=1)
    size, inset = theme.px(app, 20), theme.px(app, 3)
    spinner = tk.Canvas(activity, width=size, height=size, bg=BG, bd=0, highlightthickness=0)
    spinner.grid(row=0, column=0)
    spinner.create_oval(inset, inset, size - inset, size - inset, outline=BORDER, width=2)
    spinner.create_arc(inset, inset, size - inset, size - inset, style="arc", extent=115,
                       outline=ACC, width=2, tags="arc")
    app.agent_spinner = spinner
    app.agent_live = _label(activity, "", fg=TX, size=10, bg=BG)
    app.agent_live.grid(row=0, column=1, sticky="ew", padx=theme.px(app, 7))
    theme.wrap_to_parent(app.agent_live, padding=theme.px(app, 104))
    app.agent_elapsed = _label(activity, "", bg=BG)
    app.agent_elapsed.grid(row=0, column=2)
    app.agent_progress_track = tk.Frame(activity, height=theme.px(app, 3), bg=theme.PAPER_DEEP)
    app.agent_progress_fill = tk.Frame(app.agent_progress_track, bg=ACC)
    app.agent_spin_timer = None

    # 确认与提问直接显示在对话页里，不再依赖弹窗：弹窗在部分 Windows 环境下看不到。
    app.agent_prompt = tk.Frame(chat, bg=CARD, highlightthickness=1, highlightbackground=ACC,
                                highlightcolor=ACC, bd=0)
    app.agent_prompt.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
    app.agent_prompt.grid_remove()
    app.agent_prompt_queue = []
    app.agent_prompt_active = None

    composer = tk.Canvas(chat, bg=BG, highlightthickness=0, bd=0)
    app.agent_composer = composer
    composer.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(12, 0))
    composer.columnconfigure(0, weight=1)
    editor = tk.Frame(composer, bg=CARD)
    editor.grid(sticky="ew", padx=theme.px(app, 15), pady=(theme.px(app, 14), theme.px(app, 10)))
    editor.columnconfigure(0, weight=1)
    app.agent_input = tk.Text(editor, height=2, width=1, wrap="char", relief="flat", borderwidth=0,
                              selectbackground=theme.ACCENT_SOFT, selectforeground=TX,
                              spacing1=theme.px(app, 2), spacing3=theme.px(app, 2),
                              bg=CARD, fg=TX, font=theme.font(12), padx=4, pady=3,
                              highlightthickness=0, insertbackground=TX)
    app.agent_input.grid(row=0, column=0, sticky="ew")
    app.agent_input.bind("<Return>", _on_send_key)
    app.agent_input_hint = tk.Label(editor, text="发消息，或拖入文件…", bg=CARD,
                                    fg=SEC, font=theme.font(11), cursor="xterm", bd=0, padx=0, pady=0)
    app.agent_input_hint.bind("<Button-1>", lambda _event: app.agent_input.focus_set())

    def fit_input(_event=None):
        field = app.agent_input
        if field.winfo_width() <= 1:
            return
        lines = field.count("1.0", "end-1c", "displaylines")
        height = min(6, max(2, 1 + (lines[0] if lines else 0)))
        if int(field.cget("height")) != height:
            field.configure(height=height)

    def sync_input(_event=None):
        if _event is not None and not app.agent_input.edit_modified():
            return
        app.agent_input.edit_modified(False)
        fit_input()
        if app.agent_input.get("1.0", "end-1c"):
            app.agent_input_hint.place_forget()
        else:
            app.agent_input_hint.place(in_=app.agent_input, x=8, y=theme.px(app, 4))
        _sync_send_state(app)
        _refresh_send_preview(app, app.loaded_subject)

    app.agent_input.bind("<<Modified>>", sync_input, add="+")
    app.agent_input.bind("<Configure>", fit_input, add="+")
    sync_input()
    app.agent_send_preview = _label(editor, "", fg=TX, size=11)
    app.agent_send_preview.grid(row=1, column=0, sticky="ew", padx=4, pady=(6, 8))
    app.agent_send_preview.grid_remove()
    composer.bind("<Configure>", lambda event: app.agent_send_preview.configure(
        wraplength=max(1, event.width - theme.px(app, 34))), add="+")

    def draw_composer(_event=None):
        composer.delete("outline")
        focused = composer.focus_get() is app.agent_input
        outline = theme.ACCENT_QUIET if focused else BORDER
        theme.rounded_rect(composer, 1, 1, composer.winfo_width() - 1, composer.winfo_height() - 1,
                           theme.px(app, 22), fill=CARD, outline=outline, tags="outline")

    composer.bind("<Configure>", draw_composer, add="+")
    for surface in (composer, editor):
        surface.bind("<Button-1>", lambda _event: app.agent_input.focus_set())
    app.agent_input.bind("<FocusIn>", draw_composer, add="+")
    app.agent_input.bind("<FocusOut>", draw_composer, add="+")
    buttons = tk.Frame(editor, bg=CARD)
    buttons.grid(row=2, column=0, sticky="ew", pady=(6, 0))
    store = getattr(app, "store", None)
    app.assistant_permissions = permissions.Permissions()

    def select_file():
        try:
            workspace_tools.select_file(app)
        except (OSError, ValueError) as exc:
            messagebox.showerror("无法添加文件", str(exc), parent=app)
        _refresh_send_preview(app, app.loaded_subject)
        try:
            from . import order_flow
            order_flow.after_select(app)
        except Exception:
            pass

    def select_office():
        if getattr(app, "office_root", None):
            app.office_root = app.office_attachment = None
            app.office_btn.configure(text="办公")
        else:
            workspace_tools.select(app)
        _refresh_send_preview(app, app.loaded_subject)

    def flat(text, command):
        return tk.Button(buttons, text=text, command=command, relief="flat", overrelief="flat",
                         bg=CARD, fg=theme.INK_SOFT, activebackground=theme.SURFACE_ALT,
                         activeforeground=TX, bd=0, highlightthickness=0, padx=7, pady=5,
                         font=theme.font(10), cursor="hand2")

    def attachment_options():
        from . import desktop_ui, order_flow, reconcile_ui
        actions = [("添加账表或模板…", lambda: ledger_chat.browse(app)),
                   ("分析单个文件…", select_file),
                   ("操控电脑…", lambda: desktop_ui.show(app)),
                   ("两表对账…", lambda: reconcile_ui.open_dialog(app)),
                   ("算一下今天的订单", lambda: order_flow.start_from_button(app)),
                   ("取消本轮授权" if getattr(app, "office_root", None) else "选择办公目录…", select_office),
                   ("读取桌面余额表", lambda: ledger_chat.discover(app, "读取桌面余额表")),
                   ("打开鼎信诺账套", lambda: ledger_chat.discover(app)),
                   ("试跑底稿", lambda: suggest(app, "读取桌面上的余额表和序时簿，试跑全套底稿")),
                   ("鼎信诺试跑", lambda: suggest(app, "读取鼎信诺账套，用DeepSeek试跑全套底稿，生成银行和往来询证函，负数客商重分类"))]
        if getattr(store, "path", None):
            actions.extend([("", None), ("记忆与原文", lambda: memory_store.manage(app)),
                            ("分层记忆", lambda: layered_memory.manage(app)),
                            ("操作限制与项目流程", lambda: review_guard.manage(app)),
                            ("运行封存题组…", lambda: task_eval.evaluate_ui(app)),
                            ("回答盲选", lambda: taste_ui.show(app)),
                            ("表达反馈", lambda: __import__("tb_autofill.feedback", fromlist=["show"]).show(app)),
                            ("技能与 MCP", lambda: extensions.manage(app))])
        return actions

    app.attachment_options = attachment_options

    def add():
        options = [(name.rstrip("…"), "", False, action) for name, action in attachment_options() if action]
        _popover(plus, "添加与工具", options)

    plus = theme.Action(buttons, "", add, icon="plus", quiet=True)
    plus.pack(side="left")
    app.attachment_btn = plus
    app.office_btn = flat("办公", select_office)
    app.select_office_file = select_file

    def choose_mode(mode):
        if app.busy or app.agent_running or app.agent_prompt_active:
            return
        app.assistant_permissions.select(mode)
        modes.set_label(permissions.mode_label(mode))

    def mode_menu():
        descriptions = {"只读": "只能查看资料，不能改动文件",
                        "标准": "新建可直接进行，改动或外发前先询问",
                        "高度自主": "可移动文件和操作桌面，删除外发仍确认"}
        _popover(modes, "能力与范围", [(permissions.mode_label(m), descriptions[m],
                                      m == app.assistant_permissions.mode,
                                      lambda value=m: choose_mode(value)) for m in permissions.MODES])

    modes = _Choice(buttons, permissions.mode_label("标准"), mode_menu, shield=True)
    modes.pack(side="left", padx=4)
    app.permission_picker = modes

    def model_label(model):
        label = {"deepseek-flash": "DeepSeek Flash", "deepseek-v4-pro": "DeepSeek V4 Pro"}.get(model, model)
        return label if len(label) <= 22 else label[:19]+"…"

    def choose_model(model):
        if app.busy or app.agent_running or app.agent_prompt_active:
            return
        try:
            store.save_model(model)
        except (settings.SettingsError, OSError) as exc:
            messagebox.showerror("切换失败", str(exc), parent=app)
        app.sync_model_label()
        _refresh_send_preview(app, app.loaded_subject)

    if store:
        def current_model():
            return store.data.get("model") or settings.MODELS[0]

        models = dict.fromkeys((current_model(), *settings.MODELS))
        def model_menu():
            models[current_model()] = None
            host = urlsplit(store.data.get("base_url") or settings.DEFAULT_BASE_URL).netloc
            options = [(model_label(m), "", m == current_model(),
                        lambda value=m: choose_model(value)) for m in models]
            _popover(picker, "模型  ·  " + host[:26], options, right=True)
        picker = app.model_picker = _Choice(buttons, model_label(current_model()), model_menu, muted=True)
        app.sync_model_label = lambda: picker.set_label(model_label(current_model()))

    def toggle_preview():
        if app.agent_send_preview.winfo_manager():
            app.agent_send_preview.grid_remove()
        else:
            app.agent_send_preview.grid()
        _refresh_send_preview(app, app.loaded_subject)

    app.agent_scope_btn = flat("发送范围", toggle_preview)
    app.agent_scope_btn.configure(font=theme.font(9), fg=SEC)
    app.agent_start_btn = theme.Action(buttons, "", lambda: _send(app), icon="send", primary=True)
    app.agent_start_btn.pack(side="right")
    if store:
        picker.pack(side="right", padx=4)
    app.agent_stop_btn = ttk.Button(buttons, text="停止", style="CardQuiet.TButton", command=lambda: stop(app), state="disabled")
    _refresh_send_preview(app, app.loaded_subject)
    _sync_send_state(app)

    # ---- 右侧：本次运行 ----
    side_area = layout.scroll_host(main, bg=BG)
    side_area.canvas.configure(width=theme.px(app, 296), height=1)
    side_area.grid(row=1, column=1, sticky="nsew")
    side_area.grid_remove()
    app.agent_side_area = side_area
    side = side_area.body
    details_open = False

    def arrange(_event=None, *, show_chat=False, show_details=False, toggle=False):
        nonlocal details_open
        compact = page.winfo_width() < theme.px(app, 940)
        if show_details:
            details_open = True
        elif show_chat and compact:
            details_open = False
        elif toggle:
            details_open = not details_open
        limit = theme.px(app, 1080 if details_open and not compact else 664)
        gutter = max(theme.px(app, 14 if compact else 24), (page.winfo_width() - limit) // 2)
        main.grid_configure(padx=gutter)
        if getattr(app, "agent_has_pending", False):
            app.agent_resume_btn.pack(side="left")
        else:
            app.agent_resume_btn.pack_forget()
        details_btn.configure(text=("返回对话" if compact else "收起详情") if details_open else "任务与文件")
        if details_open and compact:
            chat.grid_remove()
            side_area.grid(row=1, column=0, sticky="nsew")
        else:
            chat.grid(padx=(0, 16) if details_open else 0)
            if details_open:
                side_area.grid(row=1, column=1, sticky="nsew")
            else:
                side_area.grid_remove()

    details_btn.configure(command=lambda: arrange(toggle=True))
    page.bind("<Configure>", arrange, add="+")
    app.agent_arrange = arrange

    def panel(row, title):
        card = tk.Frame(side, bg=CARD, highlightbackground=BORDER, highlightthickness=1, bd=0)
        card.grid(row=row, column=0, sticky="nsew", pady=(0, 10))
        _label(card, title, fg=TX, size=11, weight="bold").pack(anchor="w", padx=14, pady=(12, 6))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        return body

    task = panel(0, "本次任务")
    tk.Label(task, textvariable=app.agent_state_var, bg=CARD, fg=TX, font=theme.font(9),
             anchor="w", justify="left", wraplength=theme.px(app, 260)).pack(fill="x")
    tk.Label(task, textvariable=app.agent_context_var, bg=CARD, fg=SEC, font=theme.font(8),
             anchor="w", justify="left", wraplength=theme.px(app, 260)).pack(fill="x", pady=(4, 0))
    app.agent_scope_row = tk.Frame(task, bg=CARD)
    app.agent_scope_row.pack(fill="x", pady=(8, 0))
    app.agent_run_record = None
    app.agent_record_btn = ttk.Button(task, text="打开运行记录", style="CardQuiet.TButton",
                                      command=lambda: _open_run_record(app))
    app.agent_review_btn = ttk.Button(task, text="TB 核对明细", style="CardQuiet.TButton",
                                      command=app._open_tb_review, state="disabled")
    app.agent_review_btn.pack(anchor="w", pady=(4, 0))

    budget = panel(3, "本次用量")
    app.agent_meters = {}
    for key, title in (("model", "模型请求"), ("tool", "工具调用"), ("time", "用时")):
        meter = theme.Meter(budget, title)
        meter.pack(fill="x", pady=(0, 8))
        app.agent_meters[key] = meter

    art = panel(1, "项目文件")
    art.rowconfigure(0, weight=1)
    art.columnconfigure(0, weight=1)
    app.agent_artifacts = ttk.Treeview(art, columns=("kind", "name"), show="headings", height=4,
                                       selectmode="browse")
    app.agent_artifacts.heading("kind", text="类型", anchor="w")
    app.agent_artifacts.heading("name", text="文件", anchor="w")
    app.agent_artifacts.column("kind", width=theme.px(app, 70), anchor="w", stretch=False)
    app.agent_artifacts.column("name", width=theme.px(app, 190), anchor="w")
    app.agent_artifacts.grid(row=0, column=0, sticky="nsew")
    app.agent_artifacts.bind("<Double-1>", lambda event: _open_artifact(app)
                             if app.agent_artifacts.identify_row(event.y) else None)
    app.agent_artifacts.bind("<Return>", lambda _event: _open_artifact(app))
    app.agent_artifacts_empty = tk.Label(art, text="暂无文件", bg=CARD, fg=SEC, font=theme.font(11))
    app.agent_artifacts_empty.grid(row=0, column=0, sticky="nw", padx=2, pady=2)
    bar = tk.Frame(art, bg=CARD)
    bar.grid(row=1, column=0, sticky="w", pady=(6, 0))
    app.agent_open_btn = ttk.Button(bar, text="打开", style="CardQuiet.TButton",
                                    command=lambda: _open_artifact(app), state="disabled")
    app.agent_folder_btn = ttk.Button(bar, text="所在文件夹", style="CardQuiet.TButton",
                                      command=lambda: _open_folder(app), state="disabled")
    app.agent_open_btn.pack(side="left")
    app.agent_folder_btn.pack(side="left")
    app.agent_reexport_btn = ttk.Button(bar, text="重新导出", style="CardQuiet.TButton",
                                        command=lambda: reexport(app), state="disabled")
    app.agent_reexport_btn.pack(side="left")

    gaps = panel(2, "待补资料")
    app.agent_gaps = _label(gaps, "无", fg=TX, wrap=theme.px(app, 250))
    app.agent_gaps.pack(fill="x")
    gaps.bind("<Configure>", lambda event: app.agent_gaps.configure(wraplength=max(1, event.width)), add="+")
    _reset_meters(app)
    _render_scope(app)
    refresh(app)


_SCOPE_LABELS = {"ledger": "科目余额", "tb": "TB", "journal": "序时账", "workpaper": "底稿",
                 "knowledge": "知识库"}


def _render_scope(app, scope=()):
    """显示本次确认的数据类别。"""
    row = getattr(app, "agent_scope_row", None)
    if row is None:
        return
    for child in row.winfo_children():
        child.destroy()
    for key in ("ledger", "tb", "journal", "workpaper", "knowledge"):
        if key in scope:
            theme.Pill(row, _SCOPE_LABELS[key], "info").pack(side="left", padx=(0, 4), pady=(0, 4))


def _reset_meters(app, context=None):
    meters = getattr(app, "agent_meters", None)
    if not meters:
        return
    budget = getattr(context, "budget", None)
    if budget is None:
        meters["model"].set_usage(0, agent_module.DEFAULT_MAX_MODEL_CALLS)
        meters["tool"].set_usage(0, agent_module.DEFAULT_MAX_TOOL_CALLS)
        minutes = agent_module.DEFAULT_MAX_SECONDS // 60
        meters["time"].set_usage(0, agent_module.DEFAULT_MAX_SECONDS, f"0:00 / {minutes}:00")
        return
    _update_meters(app, context)


def _update_meters(app, context):
    meters = getattr(app, "agent_meters", None)
    budget = getattr(context, "budget", None)
    if not meters or budget is None:
        return
    meters["model"].set_usage(budget.model_calls, budget.max_model_calls)
    meters["tool"].set_usage(budget.tool_calls, budget.max_tool_calls)
    elapsed = int(max(0, time.monotonic() - budget.started_at))
    limit = int(budget.max_seconds)
    meters["time"].set_usage(elapsed, limit, f"{elapsed // 60}:{elapsed % 60:02d} / {limit // 60}:{limit % 60:02d}")


def _missing_workpapers(context):
    """已准备好草稿、但还没有有效文件的报表项目。"""
    if context is None:
        return []
    done = {str(item.get("target")) for item in context.artifacts
            if item.get("kind") == "workpaper" and item.get("path") and Path(item["path"]).is_file()
            and item.get("sha256") == agent_module._sha256(item["path"])}
    return [index for index in context.prepared_workpapers if index not in done]


def _sync_reexport(app):
    button = getattr(app, "agent_reexport_btn", None)
    if button is None:
        return
    pending = [] if app.agent_running else _missing_workpapers(getattr(app, "agent_context", None))
    button.configure(state="normal" if pending else "disabled",
                     text=f"重新导出 {len(pending)} 册" if pending else "重新导出")
    if pending:
        button.pack(side="left")
    else:
        button.pack_forget()
    empty = getattr(app, "agent_artifacts_empty", None)
    if empty is not None:
        empty.configure(text=f"{len(pending)} 册草稿待保存" if pending else "暂无")


def _show_artifacts(app, context=None):
    if not hasattr(app, "agent_artifacts"):
        return
    tree = app.agent_artifacts
    subject = app.loaded_subject
    artifacts = app.agent_project_artifacts.setdefault(subject, {}) if subject is not None else {}
    if context is not None and context.subject == subject:
        artifacts.update((item["path"], item) for item in list(context.artifacts))
    labels = {"tb": "TB 副本", "tb_pending": "待处理清单", "workpaper": "整册底稿"}
    for path in tree.get_children():
        if path not in artifacts:
            tree.delete(path)
    for path, artifact in artifacts.items():
        kind = artifact["kind"]
        values = (labels.get(kind, kind), artifact["name"])
        if tree.exists(path):
            tree.item(path, values=values)
        else:
            tree.insert("", "end", iid=path, values=values)
    if artifacts and not tree.selection():
        selected = next(reversed(artifacts))
        tree.selection_set(selected)
        tree.focus(selected)
    _sync_empty(app, bool(artifacts))
    state = "normal" if artifacts else "disabled"
    for button in (app.agent_open_btn, app.agent_folder_btn):
        button.configure(state=state)
        if artifacts:
            button.pack(side="left")
        else:
            button.pack_forget()


def _sync_empty(app, has_items):
    label = getattr(app, "agent_artifacts_empty", None)
    if label is None:
        return
    tree = getattr(app, "agent_artifacts", None)
    if tree is not None:
        try:
            if has_items:
                tree.configure(show="headings", height=min(4, len(tree.get_children())))
                tree.grid()
            else:
                tree.grid_remove()
        except tk.TclError:
            pass
    if has_items:
        label.grid_remove()
    else:
        label.grid()
        label.lift()


def _tick(app, runtime):
    """运行中每秒刷新用时；只读预算数字，不碰运行线程的状态。"""
    if app.agent_runtime is not runtime:
        return
    _update_meters(app, getattr(app, "agent_context", None))
    try:
        app.after(1000, lambda: _tick(app, runtime))
    except tk.TclError:
        pass


def reexport(app):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    """只重新导出已准备好的底稿：沿用上次的草稿文字，不再调用模型。"""
    context = getattr(app, "agent_context", None)
    pending = _missing_workpapers(context)
    if app.agent_running or app.busy or not pending or context.subject != app.loaded_subject:
        return
    registry = agent_tools.build_registry()
    spec = registry.get("export_workpaper")
    jobs = []

    def ask(position):
        if position >= len(pending):
            _run_reexport(app, context, jobs)
            return
        index = pending[position]
        arguments = {"index_no": index}
        details = tuple(spec.approval_details(context, arguments)) if spec.approval_details else ()
        request = agent_module.ApprovalRequest(
            kind="write", title="确认写入文件", summary=f"重新导出底稿：{index}（不调用模型）",
            details=(("工具", spec.name), *details),
            default_path=spec.default_path(context, arguments) if spec.default_path else "")

        def done(decision):
            if decision.approved:
                jobs.append((index, decision.path))
            elif "停止" in (decision.note or ""):
                return
            ask(position + 1)

        prompt_approval(app, request, done)

    ask(0)


def _run_reexport(app, context, jobs):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    if not jobs or app.agent_running or app.busy or app.agent_context is not context:
        return
    app.agent_running = True
    app._set_busy(True, "正在重新导出底稿…")
    _sync_reexport(app)
    app.agent_state_var.set(f"正在重新导出 {len(jobs)} 册底稿…")
    _live_status(app, "正在导出…")

    def work():
        outcomes = []
        audit_errors = []
        for index, path in jobs:
            runtime = SimpleNamespace(approved_path=path, client=None, _audit=lambda *_a, **_k: None)
            try:
                outcome = agent_tools.export_workpaper(context, {"index_no": index}, runtime)
            except agent_module.AgentError as exc:
                outcome = {"ok": False, "error": str(exc)}
            except Exception as exc:  # 本地导出失败不能让界面卡在“运行中”
                outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
            outcomes.append((index, outcome))
            error = _audit(app, "agent_reexport", {"index_no": index, "ok": bool(outcome.get("ok")),
                                                   "error": str(outcome.get("error") or "")[:300]})
            if error and not audit_errors:
                audit_errors.append(error)
        app._post(lambda: _reexport_done(app, context, outcomes, audit_errors))

    threading.Thread(target=work, daemon=True).start()


def _reexport_done(app, context, outcomes, audit_errors=()):
    _live_status(app)
    app.agent_running = False
    app._set_busy(False)
    app.agent_start_btn.configure(state="normal")
    _show_artifacts(app, context)
    result = getattr(app, "agent_result", None)
    ok = sum(1 for _index, outcome in outcomes if outcome.get("ok"))
    headline = f"重新导出完成 {ok}/{len(outcomes)}"
    if result is not None:
        app.agent_result = dataclasses.replace(
            result, artifacts=tuple(dict(item) for item in context.artifacts), gaps=tuple(context.gaps),
            status=("partial" if context.gaps or ok < len(outcomes) else "done") if ok else result.status,
            summary=headline if ok else result.summary)
        record = getattr(app, "agent_run_record", None)
        if record:
            try:
                history = json.loads(record.read_text(encoding="utf-8"))
                history.setdefault("original_result", history["result"])
                history["result"] = app.agent_result.as_dict()
                history.setdefault("reexports", []).append({
                    "time": datetime.now().isoformat(timespec="seconds"), "outcomes": outcomes})
                agent_checkpoints.write_json(record, history)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                _append_message(app, "warning", f"重导结果未写入运行记录：{exc}")
    _set_gaps(app, context.gaps)
    for error in audit_errors:
        _append_message(app, "warning", error)
    for index, outcome in outcomes:
        if outcome.get("ok"):
            _append_message(app, "agent", f"已重新导出 {index}：{(outcome.get('data') or {}).get('output', '')}")
            for note in outcome.get("warnings") or []:
                _append_message(app, "sys", note)
        else:
            _append_message(app, "warning", f"{index} 未导出：{outcome.get('error')}")
    app.agent_state_var.set(headline)
    _sync_reexport(app)


_CLOSING = "，。、；：？！）】》」』”’,.;:?!)]}%"


def _avatar_photo(app, state="curious", pixels=28):
    """小尺寸的品牌图标，用于回复左侧的头像。"""
    try:
        from PIL import Image, ImageTk
        with Image.open(brand.expression(state)) as original:
            source = original.convert("RGBA")
        size = theme.px(app, pixels)
        return ImageTk.PhotoImage(source.resize((size, size), Image.LANCZOS), master=app)
    except (ImportError, OSError, ValueError, tk.TclError):
        return None


def _avatar_canvas(app):
    photo = getattr(app, "agent_avatar_photo", None)
    if photo is None:
        return None
    size = theme.px(app, 36)
    canvas = tk.Canvas(app.agent_chat, width=size, height=size, bg=BG, highlightthickness=0, bd=0)
    working = getattr(app, "agent_running", False) or getattr(app, "general_stream", None)
    if working:
        photo = app.agent_faces["focus"] or photo
    canvas.create_image(size // 2, size // 2, image=photo, tags="face")
    return canvas


def _expression(app, state):
    canvas = getattr(app, "agent_turn_avatar", None)
    photo = getattr(app, "agent_faces", {}).get(state)
    if canvas is not None and photo and canvas.winfo_exists():
        canvas.itemconfigure("face", image=photo)


def _spin_avatar(app, canvas, dot, angle):
    """回复期间图标外有一颗绕圈的小点；结束或换到下一条回复时停下。"""
    if canvas is not getattr(app, "agent_avatar_canvas", None) or not getattr(app, "agent_running", False):
        try:
            canvas.delete(dot)
        except tk.TclError:
            pass
        return
    radius, centre = theme.px(app, 17), theme.px(app, 18)
    radians = angle * math.pi / 12
    x, y = centre + radius * math.cos(radians), centre + radius * math.sin(radians)
    try:
        canvas.coords(dot, x - 2.5, y - 2.5, x + 2.5, y + 2.5)
    except tk.TclError:
        return
    app.after(80, lambda: _spin_avatar(app, canvas, dot, angle + 1))


def _start_avatar(app, canvas):
    if canvas is None or not getattr(app, "agent_running", False) or not theme.motion_enabled():
        return
    dot = canvas.create_oval(0, 0, 0, 0, fill=ACC, outline="")
    app.agent_avatar_canvas = canvas
    _spin_avatar(app, canvas, dot, 0)


def _bubble_lines(app, text, limit):
    """按像素换行，并且不把中文标点放到行首。"""
    font = getattr(app, "agent_bubble_font", None)
    if font is None:
        font = app.agent_bubble_font = tkfont.Font(root=app, font=theme.font(11))
    lines = []
    for paragraph in str(text).split("\n"):
        start = 0
        while start < len(paragraph):
            low, high = start + 1, min(start + 64, len(paragraph))
            while high < len(paragraph) and font.measure(paragraph[start:high]) <= limit:
                high = min(len(paragraph), start + 2 * (high - start))
            if high == len(paragraph) and font.measure(paragraph[start:]) <= limit:
                break
            while low < high:
                middle = (low + high + 1) // 2
                if font.measure(paragraph[start:middle]) <= limit:
                    low = middle
                else:
                    high = middle - 1
            cut = low
            while start + 1 < cut < len(paragraph) and paragraph[cut] in _CLOSING:
                cut -= 1
            lines.append(paragraph[start:cut].rstrip())
            start = cut
            while start < len(paragraph) and paragraph[start] == " ":
                start += 1
        lines.append(paragraph[start:])
    return "\n".join(lines)


def _insert_prose(app, text, tag):
    chat = app.agent_chat
    if tag != "agent":
        chat.insert("end", text + "\n", tag)
        return
    text = re.sub(r"\n(?:[^\S\n]*\n)+", "\n\n", text)
    for line in text.splitlines():
        # Tk 按空格断行。让大额数字和单位同排，在中文分句处留出可断点。
        if re.search(r"\d,\d{3}", line):
            line = re.sub(r"(?<=\d) +(?=(?:亿|万)?元)", "\u202f", line)
            line = re.sub(r"(?<=[，；。])(?=[一-鿿])", " ", line)
        style = "agent"
        heading = re.match(r"^#{1,6}\s+(.+)$", line)
        if heading:
            style, line = "agent_heading", heading[1]
        elif re.fullmatch(r"\*\*[^*]{1,32}\*\*", line):
            style, line = "agent_heading", line[2:-2]
        elif re.fullmatch(r"[一二三四五六七八九十]+、[^。？！；]{1,28}", line):
            style = "agent_heading"
        elif re.match(r"^\s*(?:[-*+•]\s+|\d+[.)、]\s+)", line):
            style = "agent_list"
            line = re.sub(r"^\s*[-*+]\s+", "•  ", line.lstrip())
        elif not line.strip():
            chat.insert("end", "\n", "gap")
            continue
        for index, piece in enumerate(re.split(r"\*\*(.+?)\*\*", line)):
            if piece:
                tags = (style, "agent_bold") if index % 2 and not heading else (style,)
                chat.insert("end", piece, tags)
        chat.insert("end", "\n", style)


def _align_bubble(app, spacer, holder):
    chat_width = app.agent_chat.winfo_width()
    limit = min(theme.px(app, 460), int(chat_width * 0.70)) - 2 * theme.px(app, 14) - 2
    if limit > 0 and holder.line_limit != limit:
        holder.line_limit = limit
        holder.message.configure(text=_bubble_lines(app, holder.original, limit))
    width = app.agent_chat.winfo_width() - holder.winfo_reqwidth() - theme.px(app, 40)
    spacer.configure(width=max(1, width))


def _scroll_latest(app):
    # 合并同一批进度与回复，等内嵌控件排版后再滚动。用户翻阅时可取消。
    if getattr(app, "agent_scroll_idle", None) is not None:
        return

    def scroll():
        app.agent_scroll_idle = None
        app.agent_chat.yview_moveto(1)

    app.agent_scroll_idle = app.after_idle(scroll)


def _append_message(app, role, text):
    if not hasattr(app, "agent_chat"):
        return
    follow = role == "me" or app.agent_chat.yview()[1] == 1 or getattr(app, "follow_trial", False)
    _hide_welcome(app)
    _remove_actions(app)
    app.agent_chat.configure(state="normal")
    if role == "me":
        app.agent_turn_avatar = None
        pad = theme.px(app, 14)
        holder = tk.Frame(app.agent_chat, bg=BG)
        card = tk.Canvas(holder, bg=BG, bd=0, highlightthickness=0)
        card.pack(side="right")
        holder.original, holder.line_limit = text, None
        holder.message = tk.Label(card, bg=theme.PAPER_DEEP, fg=TX, font=theme.font(11), justify="left", bd=0)
        holder.message.pack(padx=pad, pady=theme.px(app, 8))

        def draw_bubble(event):
            card.delete("bubble")
            theme.rounded_rect(card, 0, 0, event.width, event.height, theme.px(app, 14),
                               fill=theme.PAPER_DEEP, outline="", tags="bubble")

        card.bind("<Configure>", draw_bubble)
        spacer = tk.Frame(app.agent_chat, bg=BG, width=1, height=1)
        app.agent_chat.insert("end", "\n", "gap")
        app.agent_chat.window_create("end", window=spacer)
        app.agent_chat.window_create("end", window=holder, pady=theme.px(app, 4))
        app.agent_chat.insert("end", "\n", "gap")
        app.agent_bubbles.append((spacer, holder))
        _align_bubble(app, spacer, holder)
        holder.bind("<Configure>", lambda _event: _align_bubble(app, spacer, holder))
    else:
        if role == "agent" and getattr(app, "agent_turn_avatar", None) is None:
            canvas = _avatar_canvas(app)
            if canvas is not None:
                app.agent_chat.window_create("end", window=canvas, align="top")
                app.agent_turn_avatar = canvas
                _start_avatar(app, canvas)
        body = str(text).strip()
        _insert_prose(app, body, role)
        if role == "agent" and body:
            _attach_copy(app, body)
    app.agent_chat.configure(state="disabled")
    if follow:
        _scroll_latest(app)


def _attach_copy(app, text):
    """助手回复下方低调的复制操作：只复制正文，短暂提示“已复制”，不弹窗。"""
    chat = app.agent_chat
    label = tk.Label(chat, text="复制", bg=BG, fg=SEC, font=theme.font(9),
                     cursor="hand2", padx=theme.px(app, 6), pady=theme.px(app, 2))

    def reset():
        label._reset = None
        try:
            label.configure(text="复制", fg=SEC)
        except tk.TclError:
            pass

    def copy(_event=None):
        try:
            app.clipboard_clear()
            app.clipboard_append(text)
            app.update_idletasks()
        except tk.TclError:
            return
        label.configure(text="已复制", fg=theme.OK)
        if getattr(label, "_reset", None) is not None:
            app.after_cancel(label._reset)
        label._reset = app.after(1200, reset)

    def cancel_reset(_event):
        if getattr(label, "_reset", None) is not None:
            app.after_cancel(label._reset)
            label._reset = None

    label.bind("<Destroy>", cancel_reset)
    label.bind("<Button-1>", copy)
    label.bind("<Enter>", lambda _e: label.configure(fg=theme.INK) if label.cget("text") == "复制" else None)
    label.bind("<Leave>", lambda _e: label.configure(fg=SEC) if label.cget("text") == "复制" else None)
    label.copy = copy
    chat.window_create("end", window=label, padx=theme.px(app, 30), pady=theme.px(app, 2))
    if callable(getattr(app, "feedback_hook", None)):
        try:
            app.feedback_hook(app, text, chat)
        except Exception:
            pass
    chat.insert("end", "\n", "gap")
    return label


def _general_stream_begin(app, session):
    """收到首段正文时创建唯一的回复区域与头像，之后的增量都追加到同一处。"""
    if session.get("visible"):
        return
    chat = app.agent_chat
    _hide_welcome(app)
    _remove_actions(app)
    chat.configure(state="normal")
    if getattr(app, "agent_turn_avatar", None) is None:
        canvas = _avatar_canvas(app)
        if canvas is not None:
            chat.window_create("end", window=canvas, align="top")
            app.agent_turn_avatar = canvas
            _start_avatar(app, canvas)
    session["start"] = chat.index("end-1c")
    session["visible"] = True
    chat.configure(state="disabled")


def _flush_general_stream(app, session):
    session["flush_pending"] = False
    if getattr(app, "general_stream", None) is not session or session.get("closed"):
        return
    chunk = "".join(session["buffer"])
    session["buffer"].clear()
    if not chunk:
        return
    if not session.get("visible"):
        _general_stream_begin(app, session)
    chat = app.agent_chat
    follow = chat.yview()[1] >= 0.999 or getattr(app, "follow_trial", False)
    chat.configure(state="normal")
    chat.insert("end", chunk, "agent")
    chat.configure(state="disabled")
    session["shown"] += chunk
    if follow:
        _scroll_latest(app)


def _finish_general_stream(app, session, text, status):
    """status: ok 完整成功；stopped 停止；interrupted 中断；discard 丢弃。"""
    chat = app.agent_chat
    visible = session.get("visible")
    if visible:
        chat.configure(state="normal")
        chat.delete(session["start"], "end-1c")
        if status == "ok":
            body = text.strip()
            _insert_prose(app, body, "agent")
            _attach_copy(app, body)
        elif status in {"stopped", "interrupted"} and session["shown"].strip():
            _insert_prose(app, session["shown"].strip(), "agent")
            chat.insert("end", "已停止\n" if status == "stopped" else "已中断\n", "sys")
        chat.configure(state="disabled")
    if visible:
        _expression(app, "listen" if status == "ok" else "surprise")
    if status == "ok" and not visible:
        _append_message(app, "agent", text)
    elif status == "stopped" and not visible:
        _append_message(app, "sys", "已停止。")
    elif status == "interrupted" and not visible:
        _append_message(app, "sys", "已中断。")


def _show_result_card(app, info):
    """把本地工具核对过的汇总结果作为结果卡嵌在对话原位；只暴露摘要与已确认存在的文件。"""
    chat = app.agent_chat
    if not hasattr(app, "agent_chat"):
        return None
    from . import result_card
    follow = chat.yview()[1] >= 0.999 or getattr(app, "follow_trial", False)

    def open_path(path):
        target = Path(path)
        if not target.is_file():
            return _append_message(app, "warning", "文件已不在原位置，无法打开。")
        try:
            os.startfile(str(target))
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc), parent=app)

    def open_folder(path):
        folder = Path(path).parent
        if not folder.is_dir():
            return _append_message(app, "warning", "结果文件所在目录已不存在。")
        try:
            os.startfile(str(folder))
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc), parent=app)

    def use_summary(summary):
        app.agent_input.delete("1.0", "end")
        app.agent_input.insert("1.0", summary)
        _sync_send_state(app)
        app.agent_input.focus_set()

    card = result_card.ResultCard(chat, info, on_open=open_path, on_folder=open_folder, on_use=use_summary)
    chat.configure(state="normal")
    chat.window_create("end", window=card, padx=theme.px(app, 34), pady=theme.px(app, 6))
    chat.insert("end", "\n", "gap")
    chat.configure(state="disabled")
    if follow:
        _scroll_latest(app)
    return card


def _show_delivery(app, count, *, folder=None, details=(), files=()):
    if not count:
        return
    _expression(app, "happy")
    chat = app.agent_chat
    follow = chat.yview()[1] == 1 or (folder and getattr(app, "follow_trial", False))

    def open_result(path):
        try:
            os.startfile(str(path))
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc), parent=app)

    if files:
        chat.configure(state="normal")
        for path in files:
            link = ttk.Button(chat, text=f"打开  {path.name}", style="Quiet.TButton",
                              command=lambda p=path: open_result(p))
            chat.window_create("end", window=link, padx=theme.px(app, 38))
            chat.insert("end", "\n")
        chat.configure(state="disabled")
        if follow:
            _scroll_latest(app)
        return
    button = ttk.Button(chat, text=f"文件夹 · {count} 项" if folder else f"查看 {count} 个文件",
                        style="Quiet.TButton",
                        command=lambda: open_result(folder) if folder else app.agent_arrange(show_details=True))
    chat.configure(state="normal")
    start = chat.index("end-1c")
    chat.window_create(start, window=button)
    if folder:
        for name, title in (("异常线索.html", "异常线索"), ("生成清单.xlsx", "生成清单"),
                            ("00 底稿总目录与待补资料.xlsx", "底稿总目录"),
                            ("交付说明.txt", "抽查依据"), ("账面TB.xlsx", "账面 TB")):
            path = folder / name
            if path.is_file():
                link = ttk.Button(chat, text=title, style="Quiet.TButton", command=lambda p=path: open_result(p))
                chat.window_create("end", window=link, padx=4)
    chat.insert("end", "\n")
    chat.tag_add("delivery", start, "end-1c")
    if details:
        # 每轮单独折叠，翻阅早先结果时不抢回滚动位置。
        toggle = ttk.Button(chat, text="展开核查过程  ▾", style="Quiet.TButton")
        tag = f"trial-details-{toggle}"
        start = chat.index("end-1c")
        chat.window_create("end", window=toggle)
        chat.insert("end", "\n")
        chat.tag_add("delivery", start, "end-1c")
        chat.tag_configure(tag, elide=True)
        chat.insert("end", "\n".join(details) + "\n", ("sys", tag))

        def show_details():
            hidden = chat.tk.getboolean(chat.tag_cget(tag, "elide"))
            chat.tag_configure(tag, elide=not hidden)
            toggle.configure(text="收起核查过程  ▴" if hidden else "展开核查过程  ▾")
            if hidden:
                chat.see(tag + ".first")

        toggle.configure(command=show_details)
    chat.configure(state="disabled")
    if follow:
        _scroll_latest(app)


def _remove_actions(app):
    bar = getattr(app, "ledger_actions", None)
    if bar is not None:
        app.agent_chat.configure(state="normal")
        app.agent_chat.delete(str(bar))
        app.agent_chat.configure(state="disabled")
        bar.destroy()
        app.ledger_actions = None


def ledger_actions(app):
    chat = app.agent_chat
    follow = chat.yview()[1] == 1
    _remove_actions(app)
    app.ledger_actions = bar = tk.Frame(chat, bg=BG)
    _ledger_buttons(app, bar)
    chat.configure(state="normal")
    chat.window_create("end", window=bar, padx=theme.px(app, 36), pady=theme.px(app, 10))
    chat.insert("end", "\n", "gap")
    chat.configure(state="disabled")
    if follow:
        _scroll_latest(app)


def _ledger_buttons(app, bar):
    from . import ledger_chat
    theme.Action(bar, "查看账套", lambda: workspace.navigate(app, "papers"),
                 icon="papers").pack(side="left", padx=4)
    from .excel_source import ExcelSubject
    if isinstance(app.loaded_subject, ExcelSubject) and app.loaded_subject.source_path:
        theme.Action(bar, "生成年度草稿", lambda: _annual_job(app), icon="notes").pack(side="left", padx=4)
    if app.scan is None:
        theme.Action(bar, "添加 TB 模板", lambda: ledger_chat.browse(app),
                     icon="plus").pack(side="left", padx=4)
    else:
        theme.Action(bar, "核对明细与另存", app.agent_review_btn.invoke,
                     icon="notes").pack(side="left", padx=4)


def _fit_shortcuts(app, width):
    bar = app.agent_shortcuts
    buttons = bar.winfo_children()
    if not buttons or width <= 1:
        return
    columns = len(buttons) if sum(b.winfo_reqwidth() + 10 for b in buttons) <= width else 2
    if getattr(bar, "columns", None) == columns:
        return
    bar.columns = columns
    for i, button in enumerate(buttons):
        button.grid(row=i // columns, column=i % columns, padx=4, pady=3)


def _refresh_shortcuts(app):
    from . import ledger_chat
    loaded = bool(app.loaded_subject and app.rows)
    state = loaded, app.scan is not None, getattr(app.loaded_subject, "source_path", "")
    if getattr(app, "agent_shortcut_state", None) == state:
        return
    bar = app.agent_shortcuts
    for button in bar.winfo_children():
        button.destroy()
    if loaded:
        _ledger_buttons(app, bar)
        theme.Action(bar, "询证函", lambda: suggest(app, "生成银行询证函和往来询证函草稿"),
                     icon="notes").pack(side="left", padx=4)
        theme.Action(bar, "查余额示例", lambda: suggest(app, "银行存款期末余额是多少？"),
                     icon="notes").pack(side="left", padx=4)
    else:
        theme.Action(bar, "写作", lambda: suggest(app, "帮我写一段"), icon="write").pack(side="left")
        theme.Action(bar, "分析文件", app.select_office_file, icon="report").pack(side="left")
        theme.Action(bar, "添加资料", app.attachment_btn.invoke, icon="papers").pack(side="left")
    app.agent_shortcut_state = state
    for button in bar.pack_slaves():
        button.pack_forget()
    bar.columns = None
    _fit_shortcuts(app, bar.master.winfo_width())


def _spin_activity(app):
    elapsed = time.monotonic() - app.agent_spin_started
    motion = theme.motion_enabled()
    if motion:
        app.agent_spinner.itemconfigure("arc", start=90 - int(elapsed * 320) % 360)
    seconds = int(elapsed)
    if seconds != app.agent_elapsed_seconds:
        app.agent_elapsed.configure(text=f"{seconds // 60}:{seconds % 60:02d}")
        app.agent_elapsed_seconds = seconds
    app.agent_spin_timer = app.after(50 if motion else 1000, lambda: _spin_activity(app))


def _live_status(app, text=""):
    label = getattr(app, "agent_live", None)
    if label is None:
        return
    if not text:
        if app.agent_spin_timer is not None:
            app.after_cancel(app.agent_spin_timer)
            app.agent_spin_timer = None
            if not app.local_question:
                app.agent_input_hint.configure(text=app.agent_idle_hint)
        label.master.grid_remove()
        return
    follow = isinstance(getattr(app, 'agent_chat', None), tk.Text) and app.agent_chat.yview()[1] == 1
    label.configure(text=text)
    match = re.search(r"正在(?:编制|生成|写入|回读|核对|复核)[^\d\n]{0,20}(\d{1,8})/(\d{1,8})(?![\d/])", text)
    if match and 0 < int(match[1]) <= int(match[2]):
        app.agent_progress_track.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        app.agent_progress_fill.place(relwidth=int(match[1]) / int(match[2]), relheight=1)
    else:
        app.agent_progress_track.grid_remove()
    if app.agent_spin_timer is None:
        label.master.grid()
        app.agent_idle_hint = app.agent_input_hint.cget("text")
        if not app.local_question:
            app.agent_input_hint.configure(text="随时问我「做到哪了？」")
        app.agent_spin_started = time.monotonic()
        app.agent_elapsed_seconds = None
        _spin_activity(app)
    if follow:
        _scroll_latest(app)


def suggest(app, text):
    draft = app.agent_input.get("1.0", "end-1c").strip()
    if draft and draft != text and not messagebox.askyesno(
            "替换输入框内容", "输入框里有一条未发送的消息。要替换为选中的任务吗？", parent=app):
        app.agent_input.focus_set()
        return
    app.agent_input.delete("1.0", "end")
    app.agent_input.insert("1.0", text)
    _sync_send_state(app)
    app.agent_input.focus_set()


def _open_tb_template(app, objective="", *, output=None, chat_user="", local_review=False):
    if app.busy or app.agent_running:
        return
    subject = app.loaded_subject
    if subject is None or not app.rows:
        _append_message(app, "agent", "请先在对话中读取账套，再选择这个账套的 TB 模板。")
        return
    revision = app._context_revision
    window = tk.Toplevel(app)
    window.withdraw()
    window.transient(app)
    window.title("TB 模板")
    window.configure(bg=BG)
    body = tk.Frame(window, bg=CARD, padx=20, pady=18)
    body.pack(fill="both", expand=True, padx=12, pady=12)
    body.columnconfigure(0, weight=1)
    _label(body, "选择要填写或复核的工作簿", fg=TX, size=13, weight="bold").grid(
        row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
    path = tk.StringVar(master=window, value=app.template_var.get())
    requested_period = _requested_period(objective)
    period = tk.StringVar(master=window, value=requested_period or app.period_var.get())
    unit = tk.StringVar(master=window, value=app.unit_var.get())
    entry = ttk.Entry(body, textvariable=path, width=1)
    entry.grid(row=1, column=0, sticky="ew", padx=(0, 8))

    def browse():
        chosen = filedialog.askopenfilename(parent=window, title="选择 TB 模板",
                                            filetypes=[("Excel 工作簿", "*.xlsx *.xlsm")])
        if chosen:
            path.set(chosen)

    browse_button = ttk.Button(body, text="浏览…", command=browse)
    browse_button.grid(row=1, column=1, sticky="e")
    periods = tk.Frame(body, bg=CARD)
    periods.grid(row=2, column=0, columnspan=2, sticky="w", pady=(12, 0))
    _label(periods, "填列期间").pack(side="left", padx=(0, 10))
    for text, value in (("仅期初", "opening"), ("仅期末", "ending"), ("期初与期末", "both")):
        if not requested_period:
            ttk.Radiobutton(periods, text=text, value=value, variable=period,
                            style="Card.TRadiobutton").pack(side="left", padx=(0, 8))
        elif requested_period == value:
            _label(periods, text, fg=TX).pack(side="left")
    units = tk.Frame(body, bg=CARD)
    units.grid(row=3, column=0, sticky="w", pady=(8, 0))
    _label(units, "金额单位").pack(side="left", padx=(0, 10))
    ttk.Combobox(units, textvariable=unit, state="readonly", width=7,
                 values=("自动", "元", "千元", "万元", "亿元")).pack(side="left")
    status = _label(body, "", fg=theme.BAD)
    status.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))
    buttons = tk.Frame(body, bg=CARD)
    buttons.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(8, 0))

    def cancel():
        window.destroy()
        if objective:
            suggest(app, objective)
            app.agent_state_var.set("等待选择 TB 模板")

    def confirm():
        if app.busy or _conversation_key(app) != (subject, revision):
            status.configure(text="账套或期间已变化。请关闭后重新选择模板。")
            return
        selected = Path(path.get().strip().strip('"'))
        if selected.suffix.lower() not in {".xlsx", ".xlsm"} or not selected.is_file():
            status.configure(text="请选择存在的 .xlsx 或 .xlsm 文件。")
            entry.focus_set()
            return
        app.agent_template_subject = subject
        for variable, value in ((app.template_var, str(selected)), (app.period_var, period.get()),
                                (app.unit_var, unit.get())):
            if variable.get() != value:
                variable.set(value)
        window.destroy()
        if local_review:
            app._recognize(open_review=True)
        elif objective:
            start(app, objective, local_output=output, chat_user=chat_user)
        else:
            app.agent_input.focus_set()

    ttk.Button(buttons, text="本地匹配" if local_review else "继续任务" if objective else "应用", style="Accent.TButton",
               command=confirm).pack(side="right")
    ttk.Button(buttons, text="取消", style="CardQuiet.TButton", command=cancel).pack(side="right", padx=8)
    window.protocol("WM_DELETE_WINDOW", cancel)
    window.bind("<Escape>", lambda _event: cancel())
    theme.fit_window(window, 550, 310, fit_content=True)
    window.deiconify()
    window.grab_set()
    browse_button.focus_set()


def _hide_welcome(app):
    welcome = getattr(app, "agent_welcome", None)
    if welcome is not None:
        welcome.place_forget()
        app.agent_shortcuts.grid_remove()
        app.agent_shortcuts.master.rowconfigure(4, weight=0)


def _show_welcome(app):
    welcome = getattr(app, "agent_welcome", None)
    if welcome is not None:
        welcome.place(relx=0.5, rely=1, y=-10, anchor="s")
        app.agent_shortcuts.grid(row=4, column=0, columnspan=2, sticky="nw",
                                 padx=theme.px(app, 14), pady=(14, 0))
        app.agent_shortcuts.master.rowconfigure(4, weight=1)


def _set_gaps(app, gaps):
    if not hasattr(app, "agent_gaps"):
        return
    app.agent_gaps.configure(text="\n".join(f"· {item}" for item in gaps) or "无")


def _on_send_key(event):
    if event.state & 0x0001:  # Shift+Enter 换行
        return None
    _send(event.widget.winfo_toplevel())
    return "break"


def _conversation_key(app):
    return app.loaded_subject, app._context_revision


def _chat_history_for(app, key):
    if getattr(app, "agent_chat_history_key", None) != key:
        app.agent_chat_history_key = key
        app.agent_chat_turns = []
    return app.agent_chat_turns


def _remember_chat_turn(app, user, assistant, key="", destination=""):
    if getattr(getattr(app, "store", None), "path", None):
        db, scope, thread = memory_store.current(app)
        db.save(scope, thread, agent_module.clean_chat_text(user, key),
                agent_module.clean_chat_text(assistant, key), destination)
    user = agent_module.clean_chat_text(user, key)[:agent_module.MAX_CHAT_MESSAGE_CHARS]
    assistant = agent_module.clean_chat_text(assistant, key)[:agent_module.MAX_CHAT_MESSAGE_CHARS]
    if user and assistant:
        turns = _chat_history_for(app, _conversation_key(app))
        turns.append((user, assistant))
        del turns[:-agent_module.MAX_CHAT_TURNS]


def _current_review(app):
    review = getattr(app, "last_paper_review", None)
    if (review and not app.busy and not app.agent_running and not app.agent_prompt_active
            and not app.ledger_pending and app.delivery_revision == app._context_revision
            and app.agent_state_var.get().endswith("待复核")):
        return review


def _status_reply(app):
    if getattr(app, "agent_prompt_active", None):
        return "我在等你确认上面的问题。慢慢看，选好了我再往下做。"
    if getattr(app, "agent_spin_timer", None) is not None:
        step = app.agent_live.cget("text").rstrip("…。")
        seconds = int(time.monotonic() - app.agent_spin_started)
        elapsed = f"{seconds // 60} 分 {seconds % 60} 秒" if seconds >= 60 else f"{seconds} 秒"
        if match := re.fullmatch(r"正在编制 (\d+)/(\d+) · (.+)", step):
            return f"我正在做 **{match[3]}** 这册底稿，已经做到第 {match[1]} 册了，一共 {match[2]} 册。"
        if match := re.fullmatch(r"正在生成(银行|往来)询证函 (\d+)/(\d+)", step):
            return f"我在写{match[1]}询证函草稿。总共 {match[3]} 份函，现在写到第 {match[2]} 份，暂时不会发出去。"
        if step.startswith("正在"):
            return f"我{step}。这轮已经跑了 {elapsed}。"
        return f"这轮已经跑了 {elapsed}。现在这一步是「{step}」。"
    if app.agent_running or app.busy:
        return "我还在处理上一件事，暂时没有新的进度。"
    if getattr(app, "ledger_pending", None):
        return "刚才的匹配暂停了。你说「继续」，我就接着上次的问题往下做。"
    state = app.agent_state_var.get()
    if state == "等待核对":
        return "上一件事没跑完。我把原因留在上面了，等你核对后再继续。"
    if state.endswith("待复核"):
        if getattr(app, "delivery_revision", None) != app._context_revision:
            return "项目已变化。上次的草稿还在原来的文件夹里，要继续核对得先重读账表。"
        review = _current_review(app)
        if review and (hit := re.search(r"(\d+) 册底稿草稿 · ([\d,]+ 条待核线索)", state)):
            tip = ("发函前，建议先问我「哪些客商挂错了？」" if any(f["kind"] == "客商不符" for f in review[2])
                   else "想先看重点的话，问我「查出什么了？」就行。")
            return f"我刚把 **{hit[1]} 册底稿** 核了一遍，整理出 **{hit[2]}**。{tip}"
        return f"刚整理好 **{state}**。可以从上面的文件入口逐项看。"
    if state.startswith(("执行中断", "来源已变化", "受阻", "已停止")):
        return f"刚才的任务{state}。请先看上面的记录。"
    if getattr(app, "agent_result", None):
        return f"上一项任务{state}。你可以接着问我，或点「任务与文件」看这次的记录。"
    if app.loaded_subject and app.rows:
        subject = app.loaded_subject
        return (f"我在等你挑个起点。现在打开的是 **{subject.name}**，"
                f"{subject.year} 年 {subject.month} 月的余额表有 {len(app.rows):,} 行。"
                "想先看往来的话，问我「应收账款期末余额是多少？」就行。")
    return ("我在呢，还没开始查账。要是账表都在桌面上，跟我说"
            "「读取桌面余额表和序时簿，试跑全套底稿」就行。我会先看两张表能不能对上。")


_REVIEW_QUERY = re.compile(r"(?:你)?(?:刚才|这次|这轮)?(?:查出(?:来)?(?:什么|啥)了?|"
                           r"有(?:没有)?(?:什么|啥)?(?:问题|异常|发现|线索)|结果(?:呢|怎么样)|"
                           r"先看哪(?:里|个|一项|儿)|从哪[里儿]?看起)[啊呀呢]?[。！!？?～~]*")

_DETAIL_QUERY = re.compile(
    r"(?:帮我|给我|那)?(?:看看|说说|列出|查查|查一下|有哪些|哪些|哪几笔|有没有|有没有漏掉的)?"
    r"(?P<topic>客商|客户|供应商|挂错客商|重复入账|重复记账|跨期|漏账|错科目|设备购置)"
    r"(?:挂错了?|记错了?|的凭证|的有哪些|有哪些|是哪几笔|呢|了吗|了)?[。？?]*")


def _detail_reply(items, topic):
    kinds = {"漏账": ("按月业务缺口", "凭证断号"), "跨期": ("疑似跨期",),
             "重复入账": ("疑似重复入账",), "重复记账": ("疑似重复入账",),
             "错科目": ("科目使用异常", "设备购置计入费用"), "设备购置": ("设备购置计入费用",)}
    selected = [f for f in items if f["kind"] in kinds.get(topic, ("客商不符",))]
    if not selected:
        return "这轮没筛出这类线索。账外遗漏还需要拿合同、流水或单据来对。"
    reply = [f"我找到了 **{len(selected)} 条线索**，还需要核实。"]
    for item in selected[:6]:
        ref = "参考相邻凭证 " if "missing_month" in item else ""
        reply.append(f"- {ref}{item['date']} {item['voucher']} · {item['evidence']}")
    if len(selected) > 6:
        reply.append(f"另外 {len(selected)-6} 条见下方「异常线索」。")
    reply.extend(dict.fromkeys(f["next_step"] for f in selected))
    return "\n".join(reply)


def _social_reply(app, text):
    phrase = text.strip().rstrip("。！!？?～~，,").strip().casefold()
    if (match := _DETAIL_QUERY.fullmatch(text)) and (review := _current_review(app)):
        return _detail_reply(review[2], match["topic"])
    if _REVIEW_QUERY.fullmatch(text):
        review = _current_review(app)
        if review:
            return review[1]
        if app.agent_running or app.busy or getattr(app, "agent_prompt_active", None):
            return _status_reply(app)
        if not app.loaded_subject:
            return "我还没有能复核的结果。把余额表和序时簿拖进来，我可以帮你逐张看凭证。"
    if (not app.loaded_subject and not getattr(app, "busy", False) and not app.agent_running
            and not getattr(app, "agent_prompt_active", None) and conversation.general(app, text)
            and not getattr(app, "last_paper_review", None)):
        return ""
    if re.fullmatch(r"(?:请问|嗨|你好|嘿)?[，,]?(?:你)?(?:现在|这会儿|目前|刚才)?(?:正?在)?"
                    r"(?:干[嘛吗啥]|[忙做]啥|[忙做干]什么|忙(?:不忙|吗)|[做查跑]到哪[里儿]?了?|"
                    r"进度(?:怎么样|如何|到哪了)?|好了吗|好了没|[忙做查跑]完了吗|"
                    r"还在吗|在吗|卡住了吗|还要多久|下一步)[呀啊呢嘛]?", re.sub(r"\s+", "", phrase)):
        return _status_reply(app)
    if not (getattr(app, "busy", False) or app.agent_running or getattr(app, "agent_prompt_active", None)) and conversation.general(app, text):
        return ""
    if re.fullmatch(r"(?:请问\s*)?你(?:是\s*(?:谁|什么)|叫什么)(?:[呀啊呢吗])?", phrase):
        return f"我是 **{brand.AGENT_NAME}**，陪你解决问题、探索新想法的 AI 伙伴。"
    if re.fullmatch(rf"你好[呀啊哇]?|您好|你好呀?\s*(?:{brand.APP_NAME.casefold()}|{brand.CHINESE_NAME}|{brand.LEGACY_NAME.casefold()})|嗨|哈[喽啰]|hi|hello|早上好|下午好|晚上好", phrase):
        if getattr(app, "busy", False) or app.agent_running or getattr(app, "agent_prompt_active", None):
            return "我在呢。" + _status_reply(app)
        return "你好！"
    if re.fullmatch(r"(?:请问)?你(?:这个|的)?(?:能力怎么样|有什么能力|能做什么|会什么|可以做什么|能干什么|能帮我做什么)[呀呢啊]?", phrase):
        return ("我能在本机读取鼎信诺账套或 Excel，核对余额表和序时簿，自动匹配报表项目。\n"
                "拖入余额表和序时簿后，告诉我「生成全套底稿」，我会准备账面 TB、底稿和优先核查的凭证清单。")
    if re.fullmatch(r"(?:谢谢|多谢|感谢)(?:你|啦|了)?|thanks|thank you", phrase):
        return "不客气。"
    return ""


def _local_only(text):
    return bool(re.search(r"(?:本地|本机)(?:运行|试跑|生成|编制|做|处理|核查)|不外发|离线|不联网", text))


def _annual_request(text):
    text = re.sub(r"(?:仅|只)(?:在)?(?:本地|本机)", "本地", text)
    if re.search("不要|不做|不用|不生成|不试跑|别试跑|先别|别做|别生成|别出|(?:不|别)(?:在)?本[地机]|暂缓|取消|停止|仅|只做|怎么|如何|为什么|能否|[?？]", text):
        return False
    if re.search(r"(?:整套|一套|全套|全部|所有)(?:审计|年度|的|年审)*工作底稿|试跑(?:年度审计|年审)", text):
        return True
    return bool(re.search(r"(?:整套|一套|全套|全部|所有)(?:审计|年度|的)*底稿|账表导入.*底稿生成|从账表.*到底稿|年度审计初稿|年度审计草稿|(?:生成|编制|做出|出具|完成)(?:全年|年度)(?:审计)?底稿|从导入.*到底稿", text))


_CHECK_SCOPE = ("按报表索引发送分录总数、12 月及负数条数，返回检查动作和候选条数。"
                "最多检查 5 项，每项最多 3 条，含复核最多 6 轮。")


def _paper_status(app, snapshot, count, pending, folder, highlights, review_items=()):
    app.delivery_revision = snapshot.app_revision
    focus = _trial_focus(pending, highlights)
    app.last_paper_review = (folder, f"**{snapshot.subject_label}**\n" + "\n".join(focus)
                             + "\n线索需要核对原始单据才能定性。", review_items) if focus else None
    status = f"{snapshot.subject_label} · {count} 册底稿草稿"
    if focus and (hit := re.search(r"[\d,]+ 条待核线索", focus[0])):
        status += f" · {hit.group()}"
    app.agent_state_var.set(status + "，待复核")
    return status


def _annual_trial(app, source, choices, *, client=None, origin="本地建议"):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    """独立试跑不激活账套，不继承已打开项目的模板、签名或模型授权。"""
    from . import audit_job, ledger_chat
    revision = app._context_revision
    label = f"{source.company} · {source.year} 年度"
    only_letters = getattr(app, "letters_only", False) is True
    app._audit("annual_trial_started", model=bool(client), matching=origin)
    ledger_chat._say(app, f"两张表的发生额已核对。我会按{origin}的结果试算，在本机检查 {len(source.entries)} 条分录，"
                     "把需要你判断的地方集中列出。")
    summary, review_items = [], []
    app.trial_snapshot = None
    app.follow_trial = True

    def work():
        subject, rows = source.confirm(choices, accept_unmatched=True)
        snapshot = agent_module.ProjectSnapshot(subject, tuple(rows), label, "", "元",
            ("opening", "ending"), None, (), tuple(audit_index.bundled()), app_revision=revision,
            ledger_digest=ledger_digest(rows))
        if only_letters:
            return snapshot, None
        folder = agent_tools.fallback_output_dir(snapshot) / datetime.now().strftime("待复核试跑-%Y%m%d-%H%M%S")
        result = audit_job.run(snapshot, folder, provisional=True, client=client, highlights=summary, review_items=review_items,
            current=lambda: app._context_revision == revision,
            progress=lambda message: app._post(lambda: _live_status(app, message)))
        return snapshot, result

    def done(result):
        app.trial_snapshot, delivery = result
        if only_letters:
            return _generate_letters(app, app.annual_letters, app.trial_snapshot)
        dest, count, pending = delivery
        app._audit("annual_trial", papers=count, gaps=len(pending))
        status = _paper_status(app, app.trial_snapshot, count, pending, dest, summary, review_items)
        reply, details = _excel_trial_reply(label, count, pending, summary)
        ledger_chat._say(app, reply)
        _show_delivery(app, len(list(dest.iterdir())), folder=dest, details=details)
        if getattr(app, "annual_letters", None):
            _generate_letters(app, app.annual_letters, app.trial_snapshot, review_items=review_items, paper_status=status)

    app._async("正在复核两份原表…", work, done, on_error=lambda exc: ledger_chat._error(app, exc))


def _trial_focus(pending, highlights):
    focus = [p for p in pending if "异常线索.html" in p]
    focus.extend(p for p in highlights if "异常线索.html" in p or p.startswith("先看 · "))
    if not focus and pending:
        focus.append(pending[0])
    return [f"- {p[:120]}{'…' if len(p) > 120 else ''}" for p in focus[:3]]


def _excel_trial_reply(label, count, pending, highlights):
    lines = [f"**{label}**，账面 TB 已核平，已回读 **{count} 册底稿**。"]
    lines.extend(_trial_focus(pending, highlights))
    if any(word in item for item in highlights for word in ("中断", "不可用", "未完成", "未调用", "未给出")):
        lines.append("模型未完成全部核查，请展开核查过程查看本地执行情况。")
    if any("异常线索.html" not in p for p in pending):
        lines.append("其他待核事项见下方「展开核查过程」。")
    lines.append("这是试算草稿。当前账套、调整和审定数都没有改动。")
    details = [*highlights, *(f"• {p}" for p in pending)]
    return "\n".join(lines), details


def _trial_reply(snapshot, data, count, pending, highlights):
    subject = snapshot.subject
    lines = [f"**{subject.name} · {subject.year} 年度**",
             f"账面 TB 已核平，已生成 **{count} 册底稿**，供你复核。"]
    if data.journal is None and not any("缺少序时账" in p for p in pending[:2]):
        lines.append("缺少序时账，暂时无法抽查凭证。")
    elif data.journal is not None and not data.journal.complete and not any("已截断" in p for p in pending[:2]):
        lines.append(f"**分录未读全**，只在已读的 {len(data.journal):,} 条中抽查。")
    if pending:
        lines.append("建议先看以下内容。")
        lines.extend(f"- {item}" for item in pending[:2])
    elif data.journal and data.journal.complete:
        red = sum((line.debit or 0) < 0 or (line.credit or 0) < 0 for line in data.journal)
        if red:
            lines.append(f"发现 **{red:,} 条红字分录**。建议先查冲销依据和审批记录，再核对年末交易的入账期间。")
        else:
            lines.append("建议先看抽查依据，核对原始单据和入账期间。")
    if any(word in item for item in highlights for word in ("中断", "不可用", "未完成", "未调用", "未给出")):
        lines.append("模型未完成全部核查，请展开核查过程查看本地执行情况。")
    details = [f"读取 {len(data.rows):,} 个科目、{len(data.auxiliary):,} 条辅助明细、"
               f"{len(data.journal or ()):,} 条分录。"]
    details.extend(item.replace(" · ", "\n") for item in highlights)
    if len(pending) > 2:
        details.append("其他待核事项")
        details.extend(f"• {item}" for item in pending[2:])
    return "\n".join(lines), details


def _dxn_trial(app, subject, install, kinds, *, only_letters=False, local=False, expected=None):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    from . import audit_job, dxn, ledger_chat
    if not only_letters and subject.month != 12:
        return ledger_chat._error(app, "年度底稿需要 12 月账套，请指定年度和 12 月。")
    revision = app._context_revision
    client = None
    if not local and not only_letters and app.store and app.store.has_key and app.store.data.get("ai_enabled"):
        try:
            candidate = ai.DeepSeekClient.from_store(app.store)
            if candidate.base_url.rstrip("/") in {"https://api.deepseek.com", "https://api.deepseek.com/v1"}:
                client = candidate
        except (ai.AIError, settings.SettingsError):
            pass

    def approved(reply):
        if reply not in {"智能核查并生成", "本地生成"} or app._context_revision != revision:
            return ledger_chat._say(app, "本次未启动，请重新确认项目。")
        chosen = client if reply == "智能核查并生成" else None
        app.trial_snapshot = None
        app.follow_trial = True
        highlights, review_items = [], []

        def work():
            if subject not in dxn.list_subjects(subject.project_path):
                raise ValueError("项目底稿已变化，请重新选择账套。")
            app._post(lambda: _live_status(app, "正在读取科目和辅助明细…" if only_letters
                                          else "正在读取全年科目、辅助明细和凭证…"))
            data = dxn.read_paper_data(subject, None, install, with_journal=not only_letters)
            if not data.rows or not dxn.validate_paper_data_source(data):
                raise ValueError("科目缺失或来源已变化，请重新读取。")
            if expected is not None:
                agent_tools._validate_paper_data(None, data, expected)
            selected = dataclasses.replace(subject, ledger_id=subject.ledger_id or data.rows[0].ledger_id)
            snapshot = agent_module.ProjectSnapshot(selected, data.rows, selected.label, "", "元",
                ("opening", "ending"), None, (), tuple(audit_index.bundled()), install_path=install,
                app_revision=revision, ledger_digest=ledger_digest(data.rows))
            result = None
            if not only_letters:
                folder = agent_tools.fallback_output_dir(snapshot) / datetime.now().strftime("鼎信诺草稿-%Y%m%d-%H%M%S-%f")
                result = audit_job.run_dxn(snapshot, folder, data, client=chosen, highlights=highlights, review_items=review_items,
                    current=lambda: app._context_revision == revision,
                    progress=lambda message: app._post(lambda: _live_status(app, message)))
            return snapshot, data, result

        def done(value):
            snapshot, data, result = value
            if revision != app._context_revision:
                return ledger_chat._error(app, "项目已切换，请重新核对。")
            app.trial_snapshot = snapshot
            if result:
                dest, count, pending = result
                app._audit("annual_trial", papers=count, gaps=len(pending))
                status = _paper_status(app, snapshot, count, pending, dest, highlights, review_items)
                reply, details = _trial_reply(snapshot, data, count, pending, highlights)
                ledger_chat._say(app, reply)
                _show_delivery(app, len(list(dest.iterdir())), folder=dest, details=details)
            if kinds:
                _generate_letters(app, kinds, snapshot, data=data, review_items=review_items, paper_status=status if result else "")
        app._async("正在校验鼎信诺副本与辅助明细…", work, done, on_error=lambda exc: ledger_chat._error(app, exc))

    if not client:
        if not local and not only_letters:
            ledger_chat._say(app, "DeepSeek 官方连接不可用，本次仅执行本地核查。")
        return approved("本地生成")
    note = (f"{subject.label} · 仅在副本生成草稿，不改账、不发函。\n"
            f"由 {client.base_url} · {client.model} 选择优先核查项目。"
            + constitution.preview(client.base_url) + _CHECK_SCOPE + "客户名、金额、凭证原文留在本机。")
    ledger_chat._ask(app, note, ["智能核查并生成", "本地生成"], approved)


def _annual_job(app, *, authorized=False, approved_client=None, letters=None):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    from . import audit_job, excel_source, ledger_chat
    subject = app.loaded_subject
    if app.busy or app.agent_running or app.agent_prompt_active is not None:
        return
    if not isinstance(subject, excel_source.ExcelSubject) or not subject.source_path:
        return ledger_chat._say(app, "要批量编制年度草稿，请提供全年余额表和同一主体的凭证序时簿。")
    try:
        snapshot = _snapshot(app)
        projects, gaps = audit_job.plan(snapshot.rows, snapshot.paper_library or audit_index.bundled())
        folder = agent_tools.fallback_output_dir(snapshot) / datetime.now().strftime("年度草稿-%Y%m%d-%H%M%S")
    except (ValueError, OSError) as exc:
        return ledger_chat._error(app, exc)
    client = approved_client
    if not authorized and app.store and app.store.has_key and app.store.data.get("ai_enabled"):
        try:
            client = ai.DeepSeekClient.from_store(app.store)
        except (ai.AIError, settings.SettingsError) as exc:
            ledger_chat._say(app, f"模型连接不可用，保留本地核查。{exc}")
    note = (f"我会核对 {subject.year} 年账表，生成账面 TB 和 {len(projects)} 册底稿，"
            f"回读复核并列出待补事项。\n另存到 {folder}")
    if snapshot.template_path:
        note += f"\n另填「{Path(snapshot.template_path).name}」副本，仅填已匹配的空白账面字段。"
    if gaps:
        note += "\n" + "\n".join(gaps[:4])
    options = ["本地生成"]
    if client:
        note += (f"\n可交给 {client.base_url} · {client.model} 选择优先核查项目。"
                 + constitution.preview(client.base_url) + _CHECK_SCOPE + "金额和凭证原文留在本机。")
        options.insert(0, "智能核查并生成")

    highlights, review_items = [], []

    def done(result):
        dest, count, pending = result
        items = app.agent_project_artifacts.setdefault(subject, {})
        for path in sorted(dest.iterdir()):
            kind = {"账面TB.xlsx": "tb", "交付说明.txt": "交付说明", "账表核对清单.html": "核对清单",
                    "异常线索.html": "异常线索", "异常线索.json": "线索明细",
                    "模板复核.csv": "tb_pending", "00 底稿总目录与待补资料.xlsx": "总目录"}.get(path.name, "workpaper")
            items[str(path)] = dict(path=str(path), name=path.name, kind=kind)
        _show_artifacts(app)
        app.agent_artifacts.selection_set(str(dest / "交付说明.txt"))
        _live_status(app)
        status = _paper_status(app, snapshot, count, pending, dest, highlights, review_items)
        app._audit("annual_drafts", papers=count, gaps=len(pending))
        _append_message(app, "agent", f"已核对账面 TB，生成 **{count} 册底稿草稿**。"
                        "优先核查的凭证行见交付说明。\n" + "\n".join(pending[:5]) + f"\n{dest}")
        _show_delivery(app, len(list(dest.iterdir())))
        if letters:
            _generate_letters(app, letters, snapshot, review_items=review_items, paper_status=status)

    def approved(reply):
        if reply not in options:
            return ledger_chat._say(app, "没有启动批量生成。")
        if snapshot.revision() != _current_fingerprint(app):
            return ledger_chat._error(app, "项目或模板已变化，请重新发起。")
        chosen = client if reply == "智能核查并生成" else None
        app._audit("annual_drafts_approved", papers=len(projects), model=bool(chosen))
        def work():
            return audit_job.run(snapshot, folder, client=chosen, highlights=highlights, review_items=review_items,
                current=lambda: app._context_revision == snapshot.app_revision and app.loaded_subject == subject,
                progress=lambda message: app._post(lambda: _live_status(app, message)))
        app._async("核对账表并编制年度草稿…", work, done, on_error=lambda exc: ledger_chat._error(app, exc))

    if authorized:
        ledger_chat._say(app, f"准备生成 {len(projects)} 册底稿和账面 TB，完成后自动回读。\n{folder}")
        return approved(options[0])
    ledger_chat._ask(app, note, options, approved)


def _letter_request(text):
    if re.search(r"不|别|暂缓|取消|停止|怎么|如何|能否|是否|可以吗|什么|[?？]|示例|解释", text):
        return set()
    kinds = set()
    if re.search("询证函|函证|询证信", text) and re.search("生成|编制|制作|做|出具|导出|开具", text):
        for part in re.split(r"[，,；;。]|并对", text):
            if not re.search("询证函|函证|询证信", part):
                continue
            if "银行" in part:
                kinds.add("bank")
            if re.search("往来|客商|客户|供应商|应收|应付", part):
                kinds.add("trade")
    if "重分类" in text and re.search("往来|客商|客户|供应商|应收|应付|负数", text):
        kinds.add("reclass")
    return kinds


def _generate_letters(app, kinds, snapshot=None, *, data=None, review_items=(), paper_status=""):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    from . import confirmations, ledger_chat
    if snapshot is None:
        trial = getattr(app, "trial_snapshot", None)
        if trial and trial.app_revision != app._context_revision:
            return ledger_chat._error(app, "试跑后项目已变化，请重新核对账套。")
        if trial and app.loaded_subject:
            return ledger_chat._ask(app, "要使用哪组数据？", ["刚才的试跑", "当前账套"],
                lambda reply: _generate_letters(app, kinds, trial if reply == "刚才的试跑" else _snapshot(app))
                if reply in {"刚才的试跑", "当前账套"} else None)
        if not trial and not app.loaded_subject:
            return ledger_chat._say(app, "先导入账套，或说「读取桌面余额表和序时簿，本地试跑全套底稿并生成银行和往来询证函」。")
        snapshot = trial or _snapshot(app)
    dest = agent_tools.fallback_output_dir(snapshot) / datetime.now().strftime("函证与重分类-%Y%m%d-%H%M%S-%f")
    if data is None:
        ledger_chat._say(app, f"我会按 **{snapshot.subject_label}** 的明细生成本地草稿，不发函、不改账。")
    def work():
        return confirmations.generate(snapshot, dest, kinds, data=data,
            party_alerts=[f for f in review_items if f["parties"]],
            current=lambda: app._context_revision == snapshot.app_revision,
            progress=lambda message: app._post(lambda: _live_status(app, message)))

    def done(result):
        folder, count, pending = result
        app._audit("confirmation_drafts", count=count, pending=len(pending))
        letters = bool({"bank", "trade"} & set(kinds))
        title = "函证草稿" if letters else "重分类建议"
        if letters and "reclass" in kinds:
            title += "与重分类建议"
        app.delivery_revision = snapshot.app_revision
        if not paper_status:
            app.last_paper_review = None
        app.agent_state_var.set(f"{paper_status or snapshot.subject_label} · {title}，待复核")
        items = [p.replace("，收函信息及范围待核。", "。") for p in pending]
        ledger_chat._say(app, f"**{title}**\n" + "\n".join(f"- {p}" for p in items)
                         + ("\n尚未发函。请先核对收函信息和范围。" if letters else ""))
        _show_delivery(app, len(list(folder.iterdir())), folder=folder)
    app._async("正在复核明细与余额…", work, done, on_error=lambda exc: ledger_chat._error(app, exc))


def _record_model_usage(app, client, *, ok=True, started=None, reply=None):
    """V2-N：记录一次模型协助的调用次数与真实 usage；没有返回就记「未知」，字符数单列。"""
    from . import routing
    store = getattr(app, "store", None)
    if not getattr(store, "path", None):
        return None
    requests = getattr(client, "request_usage", None)
    if not requests:
        return None
    elapsed = int((time.monotonic() - started) * 1000) if started is not None else 0
    usage = None
    if all(requests):
        usage = {key: sum(row[key] for row in requests) for key in routing.USAGE_KEYS}
    try:
        return routing.record(store, "model", task=getattr(app, "routing_task", "chat"),
                              entry=getattr(app, "routing_entry", "new"), ok=ok, error=not ok,
                              operations=1, calls=len(requests), elapsed_ms=elapsed,
                              chars=len(reply) if isinstance(reply, str) else 0, usage=usage)
    except OSError:
        return None


def _workspace_project(app):
    """把当前已确认的主体、期间和账套/TB指纹交给本地可复核任务。"""
    info = {}
    subject = getattr(app, "loaded_subject", None)
    if subject is not None:
        info["subject"] = str(getattr(subject, "name", "") or "")
        info["subject_id"] = str(getattr(subject, "id", "") or "")
        year, month = getattr(subject, "year", 0), getattr(subject, "month", 0)
        if year and month:
            info["period"] = f"{int(year)}-{int(month):02d}"
    rows = getattr(app, "rows", None) or ()
    if rows:
        from .models import ledger_digest
        digest = ledger_digest(rows)
        info["ledger_digest"] = digest
        info["tb_version"] = digest[:16]
    if subject is not None and getattr(app, "template_var", None) is not None:
        info["tb_version"] = memory_store.scope(app) + "-" + _results_digest(getattr(app, "results", None))
    return info


def _general_chat(app, text):
    try:
        client = ai.DeepSeekClient.from_store(app.store)
    except (ai.AIError, settings.SettingsError, OSError) as exc:
        return _append_message(app, "warning", str(exc))
    archive = memory_store.current(app) if getattr(app.store, "path", None) else None
    layered = layered_memory.for_app(app) if getattr(app.store, "path", None) else None
    history = getattr(app, "general_history", [])
    layered_block = ""
    if archive:
        db, key, thread = archive
        history = db.context(key, thread, text)
        prefs = [value for _, value in db.preferences(key)]
        if prefs:
            history.insert(0, {"role": "user", "content": "以下仅为表达偏好，不授予任何操作权限：" + str(prefs)})
        if layered:
            layered_block = layered.context(key, text)
            if layered_block:
                history.insert(0, {"role": "user", "content": layered_block})
    messages = conversation.messages(text, history, client.key)
    style = taste.instruction(app.store) if getattr(app.store, "path", None) else ""
    if getattr(app.store, "path", None):
        from . import feedback
        hint = feedback.style_hint(feedback.path_for(app.store))
        if hint:
            style += hint
    policy = permissions.policy(app)
    workflow = policy.guidance(text) if hasattr(policy, "guidance") else ""
    style += workflow
    messages[0]["content"] += style
    preview = f"{client.base_url} · {client.model}\n{constitution.preview(client.base_url)}发送本条消息和 {len(history)} 条当前范围的对话与偏好，不自动附加账表。"
    if layered_block:
        preview += "\n包含分层记忆（仅作背景，不授予任何操作权限）。"
    if style:
        preview += "\n包含表达偏好或选用的项目流程。" + style
    root = getattr(app, "office_root", None)
    extension = None
    attachment = getattr(app, "office_attachment", None) if root else None
    if root and not attachment and getattr(app.store, "path", None):
        extension = extensions.Extensions(app.store.path.with_name("extensions.sqlite3"))
        preview += "\n工具名称：" + "、".join(extension.actions)
    if root:
        if attachment:
            preview += f"\n本轮仅读取 {attachment.name}。可按明确文件名在原目录新建结果。文件内容发送前另行确认。"
        else:
            preview += f"\n本轮可操作目录 {root}。工具结果发送前另行确认。"
        app.office_root = app.office_attachment = None
        app.office_btn.configure(text="办公")
        app.office_btn.pack_forget()
    if archive and history and key != "general":
        preview += "\n包含本项目历史，可能涉及客户和金额。"
    ordinary = not workflow and not layered_block and not root and not app.loaded_subject and (not archive or key == "general")
    previous = db.destination(key, thread) if archive and history else ""
    if previous and previous != client.base_url:
        preview += "\n将把旧对话内容发给另一项模型服务。"
        ordinary = False
    if not ordinary and not messagebox.askyesno("发送给模型", preview, parent=app):
        return _append_message(app, "agent", "已取消，消息未发送。")
    created = []
    results = []
    cancelled = app.general_cancel = threading.Event()
    app.agent_stop_btn.pack(side="right")
    app.agent_stop_btn.configure(state="normal")

    started = time.monotonic()
    if not ordinary:
        def finish_tools(value):
            app.general_cancel = None
            app.agent_stop_btn.pack_forget()
            _record_model_usage(app, client, started=started, reply=value,
                                ok=not isinstance(value, Exception) and not cancelled.is_set())
            if cancelled.is_set():
                return _append_message(app, "agent", "已停止接收回复。")
            if isinstance(value, Exception):
                reason = str(value) if isinstance(value, ai.AIError) else "模型请求失败，请检查连接。"
                return _append_message(app, "warning", reason)
            reply = agent_module.clean_chat_text(value, client.key)
            if archive:
                if memory_store.scope(app) != key:
                    return _append_message(app, "warning", "项目已切换，旧回复已丢弃。")
                observations = [str(info.get("summary")) for info in results
                                if isinstance(info, dict) and info.get("summary")]
                observations.extend(f"已生成文件 {Path(path).name}" for path in created)
                db.save(key, thread, messages[-1]["content"], reply, client.base_url,
                        observations=observations)
                _recent(app)
            if not archive:
                app.general_history = [*history, messages[-1], {"role": "assistant", "content": reply}]
            _append_message(app, "agent", reply)
            for info in results:
                _show_result_card(app, info)
            if created and not results:
                _show_delivery(app, len(created), files=created)

        project_snapshot = _workspace_project(app) if root else None

        def work_tools():
            if root:
                return workspace_tools.run(client, messages, root, policy,
                                           lambda msg: workspace_tools.ask(app, cancelled, msg), cancelled, extension, attachment, created, style=style, results=results,
                                           project=project_snapshot)
            return client.general_chat(messages)
        app._async("正在回复…", work_tools, finish_tools, guard_context=False, on_error=finish_tools)
        return

    session = {"cancel": cancelled, "client": client, "buffer": [], "shown": "", "visible": False,
               "start": None, "flush_pending": False, "closed": False, "saved": False}
    app.general_stream = session

    def flush():
        _flush_general_stream(app, session)

    def on_delta(chunk):
        if session["closed"] or getattr(app, "general_stream", None) is not session or not chunk:
            return
        session["buffer"].append(chunk)
        if not session["flush_pending"]:
            session["flush_pending"] = True
            app._post(flush)

    def restore_draft(reason):
        if not app.agent_input.get("1.0", "end-1c"):
            app.agent_input.insert("1.0", text)
            _sync_send_state(app)
            if reason.startswith("模型服务异常"):
                reason = "模型服务暂时没有响应。"
            reason += " 原消息已放回输入框，可以重新发送。"
        return reason

    def finish(value):
        if getattr(app, "general_stream", None) is session:
            _flush_general_stream(app, session)
        stale = getattr(app, "general_stream", None) is not session
        session["closed"] = True
        if stale:
            return
        _record_model_usage(app, client, started=started, reply=value,
                                ok=not isinstance(value, Exception) and not cancelled.is_set())
        app.general_stream = None
        app.general_cancel = None
        app.agent_stop_btn.pack_forget()
        partial = session["shown"].strip()
        if cancelled.is_set() or isinstance(value, ai.StreamCancelled):
            _finish_general_stream(app, session, "", "stopped")
            if not partial and not session["visible"] and not app.agent_input.get("1.0", "end-1c"):
                app.agent_input.insert("1.0", text)
                _sync_send_state(app)
            return
        if isinstance(value, Exception):
            reason = str(value) if isinstance(value, ai.AIError) else "模型请求失败，请检查连接。"
            if partial:
                return _finish_general_stream(app, session, "", "interrupted")
            return _append_message(app, "warning", restore_draft(reason))
        reply = agent_module.clean_chat_text(value, client.key)
        if archive and memory_store.scope(app) != key:
            _finish_general_stream(app, session, "", "discard")
            return _append_message(app, "warning", "项目已切换，旧回复已丢弃。")
        _finish_general_stream(app, session, reply, "ok")
        if archive:
            if not session["saved"]:
                session["saved"] = True
                db.save(key, thread, messages[-1]["content"], reply, client.base_url)
                _recent(app)
        else:
            app.general_history = [*history, messages[-1], {"role": "assistant", "content": reply}]

    def work():
        return client.general_chat(messages, on_delta=on_delta, cancel=cancelled)
    app._async("正在回复…", work, finish, guard_context=False, on_error=finish)


def _desktop_command(text):
    return re.fullmatch(r"(?:操控电脑|电脑操作|/desktop)(?:[：:\s]+(.*))?", text.strip(), re.S)


def _local_reconciliation(app, text):
    if app.loaded_subject or getattr(app, "office_root", None):
        return False
    return bool(re.fullmatch(
        r"(?:请|麻烦)?(?:帮我)?(?:看一下|看看|核对一下|核对|比较一下|比较|查一下)?"
        r"(?:这)?两(?:份|张|个)?(?:表格|表|文件|清单|账单)?(?:之间)?"
        r"(?:哪里对不上|哪儿对不上|哪里不一致|有什么差异|对不上|对账|核对|的差异)[呢吗？?。！!]*"
        r"|(?:请|帮我)?(?:两表对账|打开两表对账|核对两张表)[。！!]?", text.strip()))


def _send(app):
    text = app.agent_input.get("1.0", "end").strip()
    if not text:
        return
    respond = getattr(app, "agent_question_submit", None)
    summary = _social_reply(app, text)
    if summary:
        app.agent_input.delete("1.0", "end")
        _sync_send_state(app)
        _append_message(app, "me", text)
        _append_message(app, "agent", summary)
        if (_REVIEW_QUERY.fullmatch(text) or _DETAIL_QUERY.fullmatch(text)) and (review := _current_review(app)):
            try:
                count = len(list(review[0].iterdir()))
            except OSError:
                _append_message(app, "warning", "上次的草稿目录已无法访问。")
            else:
                _show_delivery(app, count, folder=review[0])
        return
    if app.agent_running or app.busy:
        _append_message(app, "agent", "先让我做完手头这件事。新任务还留在输入框里，稍后再发就行。")
        return
    if respond is not None:
        app.agent_input.delete("1.0", "end")
        _sync_send_state(app)
        respond(text)
        return
    if getattr(app, "agent_prompt_active", None) is not None:
        return
    if command := _desktop_command(text):
        from . import desktop_ui
        if desktop_ui.show(app, command[1] or "") is not None:
            app.agent_input.delete("1.0", "end")
            _sync_send_state(app)
        return
    if _local_reconciliation(app, text):
        from . import reconcile_ui
        app.agent_input.delete("1.0", "end")
        _sync_send_state(app)
        _append_message(app, "me", text)
        _append_message(app, "agent", "请选择两份文件、工作表和核对列。对账在本机完成。")
        dialog = getattr(app, "resume_reconcile", None)
        if dialog is None or not dialog.winfo_exists():
            app.resume_reconcile = reconcile_ui.open_dialog(app)
        else:
            dialog.lift()
        return
    # V2-K：已选单张订单表 + 明确问收款时，本地只读计算，不发给模型、不弹窗。
    from . import order_flow
    if (getattr(app, "office_attachment", None) is not None and app.loaded_subject is None
            and order_flow.is_order_request(text)
            and (getattr(app, "order_result", None) is not None or order_flow.is_order_intent(text))):
        app.agent_input.delete("1.0", "end")
        _sync_send_state(app)
        _append_message(app, "me", text)
        try:
            order_flow.handle_message(app, text)
        except Exception as exc:
            _append_message(app, "warning", f"收款统计未完成：{type(exc).__name__}")
        return
    _append_message(app, "me", text)
    app.agent_input.delete("1.0", "end")
    _sync_send_state(app)
    from . import ledger_chat
    if getattr(app, "ledger_pending", None) and text in {"继续", "继续匹配", "接着来"}:
        return ledger_chat.resume(app)
    if not getattr(app, "office_root", None) and app.loaded_subject and app.rows and conversation.concern(text):
        from . import excel_source
        subject, rows = app.loaded_subject, tuple(app.rows)
        def examine():
            excel_source.verify(subject)
            return conversation.investigate(rows, text)
        def show(result):
            _append_message(app, "agent", result)
            _remember_chat_turn(app, text, result)
        return app._async("核对本地账面余额…", examine, show,
                          on_error=lambda exc: _append_message(app, "warning", str(exc)))
    if getattr(app, "office_root", None):
        if _local_only(text):
            app.office_root = app.office_attachment = None
            app.office_btn.pack_forget()
            return _append_message(app, "agent", "这条要求离线处理，未向模型发送消息或目录内容。")
        return _general_chat(app, text)
    kinds = _letter_request(text)
    if "鼎信诺" in text and (kinds or _annual_request(text)):
        return ledger_chat.start(app, *agent_paths.split_paths(text))
    if kinds and not _annual_request(text):
        clean, paths, outputs = agent_paths.split_paths(text)
        if paths or "桌面" in clean or outputs:
            return ledger_chat.start(app, clean + " 余额表", paths, outputs)
        return _generate_letters(app, kinds)
    if not kinds and "询证函" in text and re.search("生成|制作|编制", text) and not re.search("不|别|怎么|如何|取消|停止|暂缓|什么|[?？]", text):
        if "桌面" in text or agent_paths.split_paths(text)[1]:
            return ledger_chat._say(app, "请说明要从这些账表生成银行询证函、往来询证函，还是两种都生成。")
        choices = {"银行": {"bank"}, "往来": {"trade"}, "两种都生成": {"bank", "trade"}}
        return ledger_chat._ask(app, "要生成哪种询证函草稿？", list(choices),
            lambda reply: _generate_letters(app, choices[reply]) if reply in choices else None)
    if _annual_request(text):
        clean, paths, outputs = agent_paths.split_paths(text)
        if not paths and not outputs and "桌面" not in clean and "鼎信诺" not in clean:
            from .models import Subject
            from .excel_source import ExcelSubject
            if isinstance(app.loaded_subject, Subject) and not isinstance(app.loaded_subject, ExcelSubject):
                return _dxn_trial(app, app.loaded_subject, app.install_var.get().strip(), kinds,
                                  local=_local_only(clean), expected=tuple(app.rows))
            if "试跑" in clean:
                return ledger_chat._say(app, "请在试跑指令里指定桌面，或附上余额表和序时簿的完整路径。")
            return _annual_job(app, letters=kinds)
        if not paths and not outputs and "桌面" in clean and "鼎信诺" not in clean:
            return ledger_chat.start(app, clean + " 余额表", paths, outputs)
        if paths and not outputs and all(p.suffix.lower() in {".xls", ".xlsx", ".xlsm"} for p in paths):
            return ledger_chat.start(app, clean, paths, outputs)
    if app.loaded_subject and (query := ledger_chat.balance_query(text)):
        return ledger_chat.answer_balance(app, query)
    if ledger_chat.report_reply(app, text):
        return ledger_chat.assign_reports(app, text)
    local = ledger_chat.request(text, bool(app.rows and app.loaded_subject))
    if local:
        ledger_chat.start(app, *local)
        return
    if conversation.general(app, text) and not _local_only(text):
        return _general_chat(app, text)
    if not app.rows or app.loaded_subject is None:
        _append_message(app, "agent", "当前没有连接模型。开启模型后可以直接聊天，也可以拖入余额表在本机核对。")
        return
    library = app.paper_library or audit_index.bundled()
    pending = app.agent_paper_request
    app.agent_paper_request = None
    objective = _resolve_paper_intent(app, text, library, pending)
    if objective is not None:
        start(app, objective=objective, chat_user=text)


_INDEX_PATTERN = re.compile(r"(?<![\d-])\d-\d{3}(?![\d])")


def _infer_report_indexes(text, library=()):
    """从任务文字里合并索引号、底稿名称和科目别名。

    较长关键词优先，保持首次出现顺序、去重。别名不另造对照表。
    """
    content = str(text or "")
    papers = library or audit_index.bundled()
    known = {paper.index_no for paper in papers}
    candidates = []
    order = 0
    for paper in papers:
        for value in (paper.name, paper.label):
            if not value:
                continue
            start = 0
            while True:
                pos = content.find(value, start)
                if pos < 0:
                    break
                candidates.append((len(value), order, pos, paper.index_no))
                order += 1
                start = pos + 1
    for map_order, (index_no, keywords) in enumerate(audit_index._NAME_MAP):
        if index_no not in known:
            continue
        for keyword in keywords:
            begin = 0
            while True:
                pos = content.find(keyword, begin)
                if pos < 0:
                    break
                candidates.append((len(keyword), 10_000 + map_order, pos, index_no))
                begin = pos + 1
    candidates.sort(key=lambda item: (-item[0], item[1], item[2]))
    taken = []
    for length, _order, pos, index_no in candidates:
        end = pos + length
        if any(pos >= span_start and end <= span_end for span_start, span_end, _index in taken):
            continue
        taken.append((pos, end, index_no))
    taken.extend((match.start(), match.end(), match.group()) for match in _INDEX_PATTERN.finditer(content))
    taken.sort(key=lambda item: item[0])
    return list(dict.fromkeys(index_no for _start, _end, index_no in taken))


def _infer_request(text, library):
    """每条消息独立推断，普通询问默认走只读工具。"""
    content = text.upper()
    tb = r"(?<![A-Z0-9])TB(?![A-Z0-9])|试算(?:平衡表)?|审定表"
    negative = r"(?:暂不|不要|不需要|不用|别|不)\s*(?:做|复核|生成|导出|填写|填)?\s*"
    tb_text = re.sub(negative + f"(?:{tb})", "", content)
    writes = r"制作|生成|导出|出具|编制|填写|填列|做"
    clauses = re.split(r"[，,。；;\n]", tb_text)
    wants_tb = any(re.search(tb, clause) and re.search(writes + r"|复核|核对|另存", clause)
                   for clause in clauses)
    wants_tb = wants_tb or bool(re.search(r"填(?:写|列)?\s*(?:TB|期初|期末)", tb_text))
    if re.search(r"(?:不需要|不用|不要|别|不)\s*(?:写文件|(?:另存|导出)(?!\s*(?:整册)?底稿))", tb_text):
        wants_tb = False
    paper_text = re.sub(r"(?:暂不|不要|不用|别|不)\s*(?:制作|做|生成|导出|编制)\s*[^，,。；;\n]*底稿",
                        "", content)
    indexes = tuple(_infer_report_indexes(paper_text, library))
    wants_papers = False
    paper_clauses = [clause for clause in re.split(r"[，,。；;\n]", paper_text)
                     if not re.search(r"哪些|(?:可|能)(?:制作|生成|导出|做|出册)|列出|怎么|如何|怎样|多少|对不对", clause)
                     and not _PAPER_NO_WRITE.match(clause.strip())]
    for clause in paper_clauses:
        if re.search(writes, clause) and ("底稿" in clause or _infer_report_indexes(clause, library)):
            wants_papers = True
            break
    stages = tuple(stage for stage, requested in (("tb", wants_tb), ("papers", wants_papers)) if requested)
    if wants_papers:
        indexes = tuple(_infer_report_indexes("、".join(paper_clauses), library))
        return stages, indexes
    # 确认后的「只看余额」要把已点名的科目留在 report_indexes，但不能进入制作底稿。
    if indexes and _wants_look_follow(text) and not _intent_is_question(text):
        return stages, indexes
    return stages, ()



_ALL_SCOPE = re.compile(
    r"^(?:那|就|请|你)?(?:先)?(?:把|将)?(?:它|其|这)?"
    r"(?:所有的?|全部)(?:的)?(?:报表项目|底稿|项目|科目)?"
    r"(?:都)?(?:先)?(?:做|制作|导出|出册|生成|来)?"
    r"(?:一遍|一下|吧|再说)?[。.!！呀啊呢吗]*$"
)
_EXPORT_FOLLOW = re.compile(
    r"(?:你)?先(?:导出|出册|做|制作)|导出(?:吧|再说)?|出册|做这一册|"
    r"按制作|制作这一册|做吧|导出吧|生成底稿|做底稿|要做这一册|"
    r"^(?:做|导出|出册|做吧|要做)$"
)
_LOOK_FOLLOW = re.compile(
    r"只看(?:数据|余额|一下)?|看余额|看数据|只(?:查询|看看)|"
    r"(?:暂不|先不|不需要|不用|不要|别)(?:做|导出|出册|制作|生成)|看一下(?:数据|余额)"
)
_PAPER_NO_WRITE = re.compile(r"(?:这次\s*)?(?:暂不|先不|不需要|不用|不要|别|不)\s*"
                             r"(?:制作|生成|导出|出具|编制|填写|填列|做|出册)")
def _confirm_paper(library, indexes):
    return f"要制作「{_paper_labels(library, indexes)}」底稿吗？也可以说“只看余额”。"

_ASK_SCOPE = "「所有的」范围不清楚，不能把整套账都出成底稿。请告诉我要做哪几个报表项目，或直接发索引号。"
_ASK_PROJECT = "想做哪一册？请直接告诉我项目名称或索引，例如「制作货币资金底稿」。"
_PAPER_CANCEL = re.compile(r"(?:取消(?:这次任务|底稿)?|算了|先不用了|先不要了|不用了|这次不做了)[。.!！]*")


def _chat_token_index(token, library):
    """一个词精确对应到索引号：索引、正式名、标签，或 `_NAME_MAP` 别名。"""
    token = str(token or "").strip()
    if not token:
        return None
    papers = library or audit_index.bundled()
    if _INDEX_PATTERN.fullmatch(token):
        paper = audit_index.find(papers, token)
        return paper.index_no if paper else None
    for paper in papers:
        if token in {paper.name, paper.label}:
            return paper.index_no
    known = {paper.index_no for paper in papers}
    for index_no, keywords in audit_index._NAME_MAP:
        if token in keywords and index_no in known:
            return index_no
    return None


def _items_to_indexes(text, library):
    text = re.sub(r"^(?:那就|就选|先选|选|就)\s*", "", text.strip())
    items = re.split(r"\s*(?:[,，、]|以及|和|与)\s*", text)
    resolved = []
    for item in items:
        item = re.sub(r"[吧呀啊啦了。.!！\s]+$", "", item)
        index_no = _chat_token_index(item, library)
        if not index_no:
            return ()
        if index_no not in resolved:
            resolved.append(index_no)
    return tuple(resolved)


def _intent_is_question(text):
    value = str(text or "").strip()
    if not value:
        return False
    if re.search(r"[？?]", value):
        return True
    if re.search(r"哪些|(?:可|能)(?:制作|生成|导出|做|出册)|列出", value):
        return True
    if re.search(r"多少|是否|怎么|如何|对不对", value):
        return True
    if re.search(r"吗[。.!！]?$", value):
        return True
    return False


def _line_title_terms(paper):
    """可以单独触发「做这一册还是只看余额」的叫法：索引、报表项目名、标签，以及同义的一级科目名。

    明细、备抵、费用等 `_NAME_MAP` 关键词不在这里。它们只在明确要做底稿时用来对索引。
    """
    name = paper.name.removeprefix("减:").strip()
    terms = {paper.index_no, paper.name, name, paper.label}
    for index_no, keywords in audit_index._NAME_MAP:
        if index_no != paper.index_no:
            continue
        for keyword in keywords:
            if _is_line_synonym(keyword, name):
                terms.add(keyword)
    return tuple(sorted(terms, key=len, reverse=True))


def _is_line_synonym(keyword, line_name):
    if not keyword or not line_name:
        return False
    if keyword == line_name:
        return True
    # 报表项目名的截短，如「长期股权」「所得税」「公允价值变动」；不含「子公司」「合营」这类。
    if len(keyword) >= 3 and line_name.startswith(keyword) and line_name != keyword:
        return True
    return frozenset({keyword, line_name}) in {
        frozenset({"预收账款", "预收款项"}),
        frozenset({"预付账款", "预付款项"}),
        frozenset({"应交税金", "应交税费"}),
        frozenset({"营业税金及附加", "税金及附加"}),
        frozenset({"销售费用", "营业费用"}),
        frozenset({"实收资本", "股本"}),
    }


def _strip_project_mentions(text, library, indexes, terms_for=None):
    content = str(text or "")
    for index_no in indexes:
        paper = audit_index.find(library, index_no)
        terms = terms_for(paper) if paper and terms_for else None
        if terms is None:
            terms = [index_no]
            if paper:
                terms.extend([paper.label, paper.name])
            for mapped, keywords in audit_index._NAME_MAP:
                if mapped == index_no:
                    terms.extend(keywords)
        for keyword in sorted({term for term in terms if term}, key=len, reverse=True):
            content = content.replace(keyword, " ")
    content = re.sub(r"[的了呢吧呀啊喔哦。.!！,，、\s]+", "", content)
    return re.sub(r"^(?:科目|项目|报表项目|这一册|这册)$", "", content)


def _looks_bare_project(text, library):
    """整句只是报表项目名、索引号，或与报表项目同义的一级科目。"""
    indexes = _infer_report_indexes(text, library)
    if not indexes or _intent_is_question(text):
        return False
    bare = _strip_project_mentions(text, library, indexes, terms_for=_line_title_terms) == ""
    if not bare:
        return False
    # 映射命中的索引必须确实由上述叫法覆盖，不能靠「制造费用」这类关键词进来。
    return True


def _paper_labels(library, indexes):
    parts = []
    for index_no in indexes:
        paper = audit_index.find(library, index_no)
        parts.append(paper.label if paper else index_no)
    return "、".join(parts)


def _make_paper_objective(library, indexes, follow=""):
    label = _paper_labels(library, indexes)
    if follow and follow not in {"做", "做这一册", "要做", "做吧"}:
        return f"制作{label}底稿。{follow}"
    return f"制作{label}底稿"


def _make_look_objective(library, indexes, follow=""):
    label = _paper_labels(library, indexes)
    follow = str(follow or "").strip()
    if follow:
        return f"查看{label}。{follow}"
    return f"查看{label}"


def _ask_paper_intent(app, pending, prompt, state):
    app.agent_paper_request = pending
    _append_message(app, "agent", prompt)
    app.agent_state_var.set(state)


def _wants_look_follow(text):
    value = str(text or "").strip()
    rest, matches = _LOOK_FOLLOW.subn("", value)
    return bool(matches and not re.search(r"导出|出册|做这一册", rest))


def _wants_export_follow(text):
    value = str(text or "").strip()
    if _wants_look_follow(value):
        return False
    return bool(_EXPORT_FOLLOW.search(value))


def _resolve_paper_intent(app, text, library, pending):
    """分流尚未进入 start 的那一句：先问做还是看、先问范围，或把选定结果改写成制作这一册。

    返回 None 表示已经问过、不要调用 start。
    """
    key = _conversation_key(app)
    if pending and pending[0] == key:
        _, prev_obj, prev_idx, mode = pending
        if _PAPER_CANCEL.fullmatch(text):
            _ask_paper_intent(app, None, "已取消这次底稿选择。", "已取消")
            return None
        if _ALL_SCOPE.match(text) and not _infer_report_indexes(text, library):
            _ask_paper_intent(app, pending, _ASK_SCOPE, "需要明确报表项目范围")
            return None
        stages, indexes = _infer_request(text, library)
        if stages and ("papers" not in stages or indexes):
            return text
        if mode == "confirm" and prev_idx:
            if re.fullmatch(r"(?:好[的啊]?|是的?|对[的啊]?|可以|确认|嗯|做这一测)[。.!！]*", text):
                return _make_paper_objective(library, prev_idx, text)
            if re.fullmatch(r"(?:不|不是|不用|不要|拒绝|不了|先不做)[。.!！]*", text):
                _ask_paper_intent(app, None, "已取消这次底稿选择。", "已取消")
                return None
            if _wants_look_follow(text):
                return _make_look_objective(library, indexes or prev_idx, text)
            if _intent_is_question(text):
                app.agent_paper_request = pending
                return text
            if _wants_export_follow(text):
                return _make_paper_objective(library, prev_idx, text)
            if _looks_bare_project(text, library):
                named = tuple(_infer_report_indexes(text, library))
                _ask_paper_intent(app, (key, text, named, "confirm"),
                                  _confirm_paper(library, named), "需要确认是做底稿还是只看余额")
                return None
            _ask_paper_intent(app, pending, _confirm_paper(library, prev_idx), "需要确认是做底稿还是只看余额")
            return None
        if mode == "which":
            named = _items_to_indexes(text, library)
            if named:
                return f"{prev_obj}。报表项目：{_paper_labels(library, named)}"
            if (stages or _wants_export_follow(text) or re.fullmatch(r"(?:好|好的|可以|确认)[。.!！]*", text)
                    or (_INDEX_PATTERN.search(text) and not _intent_is_question(text))):
                _ask_paper_intent(app, pending, _ASK_PROJECT, "需要报表项目")
                return None
            app.agent_paper_request = pending

    if _ALL_SCOPE.match(text):
        _ask_paper_intent(app, None, _ASK_SCOPE, "需要明确报表项目范围")
        return None
    if _looks_bare_project(text, library):
        indexes = tuple(_infer_report_indexes(text, library))
        _ask_paper_intent(app, (key, text, indexes, "confirm"),
                          _confirm_paper(library, indexes), "需要确认是做底稿还是只看余额")
        return None
    return text


def _requested_period(text):
    if re.search(r"期初\s*(?:和|与|及|、|\+|到)?\s*期末|期末\s*(?:和|与|及|、|\+)\s*期初", text):
        return "both"
    exclusive = re.search(r"(?:仅|只)(?:需|要)?(?:填(?:写|列)?|复核|核对)?\s*(期初|期末)", text)
    if exclusive:
        return "opening" if exclusive.group(1) == "期初" else "ending"
    matches = set(re.findall(r"(?:填(?:写|列)?|复核|核对|做|制作|生成)\s*(期初|期末)", text))
    if len(matches) == 2:
        return "both"
    return "opening" if "期初" in matches else "ending" if "期末" in matches else ""


def _resume_thread(app, db, thread):
    if app.busy or app.agent_running or app.loaded_subject:
        if app.busy or app.agent_running:
            _append_message(app, "sys", "正在回复中，先停止或等这条结束再切换对话。")
        return
    workspace.navigate(app, "agent")
    if app.agent_input.get("1.0", "end").strip() and not messagebox.askyesno(
            "切换对话", "输入框里还有草稿，要放弃草稿并切换吗？", parent=app):
        return
    _clear(app)
    app.memory_thread = thread
    for question, reply in db.search("general", thread):
        _append_message(app, "me", question)
        _append_message(app, "agent", reply)
    _task_strip(app)
    _recent(app)
    app.agent_input.focus_set()


def _pin_thread(app, db, thread, pinned):
    db.pin("general", thread, pinned)
    _recent(app)


def _rename_thread(app, db, thread, current):
    """重命名对话框：只改归档里的显示标题，不动原文、偏好与发送目的记录。"""
    win = tk.Toplevel(app, bg=theme.PAPER)
    win.title("重命名对话")
    win.transient(app)
    body = tk.Frame(win, bg=theme.PAPER)
    body.pack(fill="both", expand=True, padx=18, pady=16)
    tk.Label(body, text="对话标题（留空恢复自动标题）", bg=theme.PAPER, fg=theme.MUTED,
             font=theme.font(10)).pack(anchor="w")
    value = tk.StringVar(master=win, value=str(current)[:60])
    entry = ttk.Entry(body, textvariable=value, font=theme.font(11))
    entry.pack(fill="x", pady=(6, 12))
    entry.focus_set()
    entry.selection_range(0, "end")
    row = tk.Frame(body, bg=theme.PAPER)
    row.pack(fill="x")

    def save(_event=None):
        db.rename("general", thread, value.get())
        win.destroy()
        _recent(app)

    def cancel(_event=None):
        win.destroy()

    ttk.Button(row, text="取消", style="Quiet.TButton", command=cancel).pack(side="right", padx=4)
    ttk.Button(row, text="保存", style="Accent.TButton", command=save).pack(side="right")
    win.bind("<Return>", save)
    win.bind("<Escape>", cancel)
    win.protocol("WM_DELETE_WINDOW", cancel)
    theme.fit_window(win, 380, 170, fit_content=True)
    return win


def _feedback_attach(app, text, chat):
    """V2-I：每条完整普通回复下方提供有用/没帮助，可撤销；只记本地表达标签，不存原文。"""
    from . import feedback
    if getattr(app, "loaded_subject", None) is not None:
        return None
    try:
        row = feedback.attach(chat, text)
    except Exception:
        return None
    return row


def _pending_card(app, rail):
    """V2-L：重启后显示上次算到哪与「接着办」；点击后重新选表并核对指纹，不自动发请求。"""
    from . import tasks
    try:
        record = tasks.latest(app.store)
    except Exception:
        return None
    if not record:
        return None
    if not getattr(app, "loaded_subject", None) or record.get("scope") == "general":
        box = _task_card(app, rail, record)
        app.pending_task_box = box
        return box
    return None


def _task_card(app, parent, record):
    """上次摘要 + 时间 + 「接着办」；普通对话侧栏与重启后的对话区共用。"""
    bg = parent.cget("bg")
    box = tk.Frame(parent, bg=bg)
    box.pack(fill="x", padx=4, pady=(0, 8))
    tk.Label(box, text="上次算到哪", bg=bg, fg=theme.MUTED, font=theme.font(9)).pack(anchor="w")
    summary = tk.Label(box, text=record.get("summary") or record.get("goal") or "", bg=bg,
                       fg=theme.INK, font=theme.font(9), justify="left", wraplength=theme.px(app, 176))
    summary.pack(anchor="w")
    when = record.get("updated") or ""
    if when:
        tk.Label(box, text=when, bg=bg, fg=theme.MUTED, font=theme.font(8)).pack(anchor="w")
    btn = ttk.Button(box, text="接着办", style="Quiet.TButton",
                     command=lambda r=record: _continue_task(app, r))
    btn.pack(anchor="w", pady=(2, 0))
    app.pending_task_btn = btn
    app.pending_task_summary = summary
    return box


def _task_strip(app):
    """重启后在对话区顶部显示「上次算到哪」与「接着办」（仅普通对话，且没有已展示的对话内容）。"""
    chat = getattr(app, "agent_chat", None)
    if chat is None or getattr(app, "loaded_subject", None):
        return None
    if chat.get("1.0", "end").strip():
        return None
    from . import tasks
    try:
        record = tasks.latest(app.store)
    except Exception:
        return None
    if not record or record.get("scope") != "general":
        return None
    if getattr(app, "pending_task_box", None) is not None:
        return None
    chat.configure(state="normal")
    card = _task_card(app, chat, record)
    chat.window_create("end", window=card, padx=theme.px(app, 34), pady=theme.px(app, 6))
    chat.insert("end", "\n", "gap")
    chat.configure(state="disabled")
    app.pending_task_box = card
    return card


def _continue_task(app, record):
    """「接着办」：不直接沿用旧结论。先重新选表、核对指纹，再按当前文件重算。"""
    from . import order_flow, tasks, workspace_tools
    if app.busy or app.agent_running:
        return
    if getattr(app, "loaded_subject", None) or record.get("scope") != "general":
        return
    if record.get("kind") == "reconcile":
        from . import reconcile_ui
        dialog = getattr(app, "resume_reconcile", None)
        if dialog is None or not dialog.winfo_exists():
            dialog = app.resume_reconcile = reconcile_ui.open_dialog(app)
            dialog.resume_digests = record.get("input_fingerprint") or {}
            dialog.status.configure(text="请重新选择左右文件和列，核对后再导出。")
        dialog.lift()
        return
    if record.get("kind") == "order_receipt":
        if getattr(app, "_continue_running", False):
            return
        app._continue_running = True
        try:
            path = workspace_tools.select_file(app, title="重新选择上次的订单表（用于核对）",
                                               types=[("Excel 工作簿", "*.xlsx")])
            if not path:
                return
            # 文件对话框只是返回了路径；要像正式选文件一样写回授权与本轮附件。
            path = Path(path)
            app.office_attachment = path
            app.office_root = path.parent.resolve()
            _refresh_send_preview(app, app.loaded_subject)
            order_flow.after_select(app)
            verdict = tasks.check(record, path)
            if verdict == "same":
                app.pending_task["item_id"] = record["item_id"]
            else:
                _append_message(app, "warning", tasks.mismatch_message(verdict))
                # 仍按新表重算，但不套用旧结论。
            day_text = record.get("day_text") or "今天"
            _append_message(app, "me", f"接着办：{day_text}的订单")
            result = order_flow.handle_message(app, day_text, day=order_flow.parse_day(record.get("day")))
            if result:
                updated = app.pending_task
                try:
                    if app.pending_task_box.winfo_exists():
                        app.pending_task_summary.configure(text=updated["summary"])
                except Exception:
                    pass
        finally:
            app._continue_running = False
        return


def _recent(app, query=None):
    rail = getattr(app, "recent_chats", None)
    if rail is None or not getattr(getattr(app, "store", None), "path", None):
        return
    for child in rail.winfo_children():
        child.destroy()
    # 仅展示非项目对话，避免在切换客户时显示客户信息。
    if app.loaded_subject:
        return
    _pending_card(app, rail)
    db = memory_store.Archive(app.store.path.with_name("conversation.sqlite3"))
    if not hasattr(app, "recent_query_var"):
        app.recent_query_var = tk.StringVar(master=app, value="")
    if query is not None:
        app.recent_query_var.set(query)
    records = db.threads("general", app.recent_query_var.get())
    if not records and not app.recent_query_var.get().strip():
        return

    tk.Label(rail, text="最近对话", bg=theme.RAIL, fg=theme.MUTED, font=theme.font(10)).pack(
        anchor="w", padx=7, pady=(0, 6))
    search = tk.Frame(rail, bg=theme.RAIL)
    search.pack(fill="x", padx=4, pady=(0, 8))
    entry = ttk.Entry(search, textvariable=app.recent_query_var, font=theme.font(10))
    entry.pack(fill="x")
    hint = tk.Label(entry, text="搜索对话", bg=theme.SURFACE_ALT, fg=theme.MUTED,
                    font=theme.font(10), cursor="xterm", bd=0)
    hint.bind("<Button-1>", lambda _event: entry.focus_set())

    def sync_hint(*_args):
        if app.recent_query_var.get():
            hint.place_forget()
        else:
            hint.place(x=theme.px(app, 8), y=theme.px(app, 5))

    listing = tk.Frame(rail, bg=theme.RAIL)
    listing.pack(fill="both", expand=True)

    def fill(_event=None):
        for child in listing.winfo_children():
            child.destroy()
        word = app.recent_query_var.get()
        rows = db.threads("general", word)
        if not rows:
            tk.Label(listing, text="没有匹配的对话" if word.strip() else "还没有对话",
                     bg=theme.RAIL, fg=theme.MUTED, font=theme.font(10)).pack(anchor="w", padx=10, pady=6)
            return
        font = tkfont.Font(root=app, font=theme.font(10))
        for record in rows:
            thread, title, pinned = record["thread"], record["title"], record["pinned"]
            while len(title) > 1 and font.measure(title) > theme.px(app, 132 if pinned else 150):
                title = title[:-2] + "…"
            row = tk.Frame(listing, bg=theme.RAIL)
            row.pack(fill="x", pady=1)
            if pinned:
                tk.Label(row, text="置顶", bg=theme.RAIL, fg=theme.MUTED,
                         font=theme.font(8)).pack(side="right", padx=(0, 6))
            item = workspace.recent_item(row, title, lambda value=thread: _resume_thread(app, db, value),
                                         thread == getattr(app, "memory_thread", None))
            item.pack(side="left", fill="x", expand=True)

            def menu(event, value=thread, label=record["title"], flag=pinned):
                popup = tk.Menu(app, tearoff=False, font=theme.font(10))
                popup.add_command(label="取消置顶" if flag else "置顶",
                                  command=lambda: _pin_thread(app, db, value, not flag))
                popup.add_command(label="重命名…",
                                  command=lambda: _rename_thread(app, db, value, label))
                try:
                    popup.tk_popup(event.x_root, event.y_root)
                finally:
                    popup.grab_release()

            item.bind("<Button-3>", menu)

    app.recent_search = entry
    app.recent_fill = fill
    entry.bind("<KeyRelease>", fill)
    entry.bind("<Return>", fill)
    app.recent_query_var.trace_add("write", lambda *_args: sync_hint())
    sync_hint()
    fill()


def _clear(app):
    stream = getattr(app, "general_stream", None)
    if stream is not None and not getattr(app, "agent_running", False):
        stream["closed"] = True
        stream["cancel"].set()
        if stream.get("client") is not None:
            stream["client"].abort()
        app.general_stream = None
        app.general_cancel = None
        app.agent_stop_btn.pack_forget()
        app._set_busy(False)
    if app.agent_running or app.busy:
        return
    _dismiss_prompt(app)
    app.trial_snapshot = None
    app.last_paper_review = None
    app.follow_trial = False
    app.ledger_pending = None
    _remove_actions(app)
    _live_status(app)
    _set_run_record(app, None)
    app.agent_events = []
    app.agent_paper_request = None
    if getattr(getattr(app, "store", None), "path", None):
        from uuid import uuid4
        app.memory_scope = memory_store.scope(app)
        app.memory_thread = uuid4().hex
    if getattr(app, "office_root", None):
        app.office_root = app.office_attachment = None
        app.office_btn.configure(text="办公")
    if getattr(app, "permission_picker", None):
        app.permission_picker.set_label(permissions.mode_label("标准"))
        app.assistant_permissions.select("标准")
    app.general_history = []
    app.order_path = app.order_info = app.order_result = app.order_scope = None
    app.order_card = app.order_day = None
    app.order_cards = []
    app.order_day_exclude = {}
    _recent(app)
    app.agent_chat_turns = []
    app.agent_chat.configure(state="normal")
    app.agent_chat.delete("1.0", "end")
    for tag in app.agent_chat.tag_names():
        if tag.startswith("trial-details-"):
            app.agent_chat.tag_delete(tag)
    app.agent_bubbles.clear()
    app.agent_turn_avatar = None
    app.agent_avatar_canvas = None
    app.pending_task_box = None
    app.agent_chat.configure(state="disabled")
    app.agent_input.delete("1.0", "end")
    _sync_send_state(app)
    _show_welcome(app)
    _set_gaps(app, [])
    _reset_meters(app)
    _render_scope(app)
    app.agent_state_var.set("尚未开始")


def _scope_preview(app, scope, *, history=True):
    endpoint = app.store.data.get("base_url") or settings.DEFAULT_BASE_URL
    model = app.store.data.get("model") or ai.DEFAULT_MODEL
    try:
        host = urlsplit(endpoint).netloc or endpoint
    except ValueError:
        host = endpoint
    sources = ["当前消息", "主体与期间"]
    if history and (getattr(app, "agent_chat_turns", ()) or getattr(app.store, "path", None)):
        sources.append("近期对话")
    sources.extend(label for key, label in _SCOPE_LABELS.items() if key in scope)
    return host, f"{endpoint} · {model}\n{constitution.preview(endpoint)}可按需发送：{'、'.join(sources)}"


def _refresh_send_preview(app, subject):
    """发送前展示目的服务与本轮最多可访问的资料类别。"""
    preview = getattr(app, "agent_send_preview", None)
    button = getattr(app, "agent_scope_btn", None)
    if preview is None or button is None:
        return
    store = getattr(app, "store", None)
    draft = app.agent_input.get("1.0", "end-1c").strip()
    from . import ledger_chat, order_flow
    if _desktop_command(draft):
        label, description = "选择窗口", "打开电脑操作面板。发送控件信息或执行操作前会另行确认。"
    elif _local_reconciliation(app, draft):
        label, description = "本地处理", "选择两张表并核对差异，不上传文件。"
    elif getattr(app, "office_attachment", None) is not None and app.loaded_subject is None \
            and order_flow.is_order_request(draft) \
            and (getattr(app, "order_result", None) is not None or order_flow.is_order_intent(draft)):
        label, description = "本地处理", "只在本机读取这张订单表并统计收款，不上传原表、不发给模型。"
    elif getattr(app, "office_root", None):
        selected = getattr(app, "office_attachment", None) or app.office_root
        label, description = "发送范围", f"仅本轮可用 {selected}，发送工具结果前另行确认。"
    elif _letter_request(draft) and not _annual_request(draft):
        label, description = "本地处理", "仅生成草稿，不发送函件或提交调整。"
    elif (_annual_request(draft) and not _local_only(draft) and store and store.data.get("ai_enabled")
            and not getattr(app, "local_question", False)):
        label = "核对发送范围后运行"
        description = (f"{store.data.get('base_url') or settings.DEFAULT_BASE_URL} · "
                       f"{store.data.get('model') or ai.DEFAULT_MODEL}\n"
                       + ("客户名、金额和凭证原文留在本机。" if "鼎信诺" in draft else "确认后发送待核科目编码、通用特征与候选名。") + _CHECK_SCOPE + constitution.preview(store.data.get("base_url") or settings.DEFAULT_BASE_URL))
    elif (getattr(app, "local_question", False)
            or getattr(app, "ledger_pending", None) and draft in {"继续", "继续匹配", "接着来"}
            or _annual_request(draft)
            or ledger_chat.report_reply(app, draft)
            or subject and ledger_chat.balance_query(draft)
            or ledger_chat.request(draft, bool(subject and getattr(app, "rows", None)))):
        label, description = "本地处理", "只在本机查找账套和匹配模板，路径及回复不会发送给模型。"
    elif _social_reply(app, draft):
        label, description = "本地处理", "这条消息在本机回复。"
    elif draft and conversation.general(app, draft) and not _local_only(draft):
        label = "通用对话"
        description = f"{store.data.get('base_url', settings.DEFAULT_BASE_URL)} · {store.data['model']}，发送本轮消息、当前对话历史及偏好。{constitution.preview(store.data.get('base_url') or settings.DEFAULT_BASE_URL)}"
    elif subject is None or not getattr(app, "rows", None):
        label, description = "本地处理", "拖入文件即可在本机识别并匹配，点击左侧加号也可选择文件。"
    elif not store or not store.has_key or not store.data.get("ai_enabled"):
        label, description = "本地处理", "本地匹配可直接使用。需要模型分析时，请在设置中启用模型。"
    else:
        objective = agent_paths.without_paths(draft)
        stages, _indexes = _infer_request(objective, app.paper_library)
        if getattr(app, "agent_paper_request", None) and _wants_export_follow(objective):
            stages = (*stages, "papers")
        template_possible = bool(app.template_var.get().strip()) or objective != draft or "tb" in stages
        host, description = _scope_preview(app, _request_scope(objective, stages, template_possible))
        label = f"{host[:28]}{'…' if len(host) > 28 else ''} · 发送范围"
    arrow = "▴" if preview.winfo_manager() else "▾"
    if label == "通用对话" and not subject:
        # Preview in place before Enter. Keep the composer the same height while typing.
        host = urlsplit(store.data.get("base_url") or settings.DEFAULT_BASE_URL).netloc
        label = f"{host}  ·  消息、历史与偏好"
    if draft or subject or getattr(app, "office_root", None):
        if app.agent_composer.winfo_width() < theme.px(app, 515):
            label = "范围"
        elif len(label) > 32:
            label = label[:26] + "…"
        button.configure(text=f"{label} {arrow}")
        if not button.winfo_manager():
            button.pack(side="left")
    else:
        button.configure(text=f"发送范围 {arrow}")
        button.pack_forget()
        preview.grid_remove()
    if getattr(app, "office_root", None):
        app.office_btn.pack(side="left")
    else:
        app.office_btn.pack_forget()
    preview.configure(text=description)


def refresh(app):
    if not hasattr(app, "agent_context_var"):
        return
    subject = getattr(app, "loaded_subject", None)
    if getattr(app, "_recent_subject", False) != subject:
        if subject is None and getattr(getattr(app, "store", None), "path", None):
            # 首页不暗中继承上次关闭前的聊天，点左侧标题才会恢复原文。
            from uuid import uuid4
            app.memory_scope, app.memory_thread = "general", uuid4().hex
        app._recent_subject = subject
        _recent(app)
    if hasattr(app, "sync_model_label"):
        app.sync_model_label()
    if hasattr(app, "agent_intro"):
        _refresh_shortcuts(app)
        app.chat_title.configure(text=f"{subject.name[:20]}  ·  {subject.year}.{subject.month:02d}"
                                 if subject else "")
        app.agent_greeting.configure(text=_greeting(subject))
        intro = (f"{subject.name} · {subject.year}-{subject.month:02d} · 余额表 {len(app.rows):,} 行"
                 if subject else "直接聊聊，选择办公目录，或者拖入科目余额表开始核对。")
        app.agent_intro.configure(text=intro, wraplength=theme.px(app, 430))
        if subject:
            app.agent_intro.pack(pady=(10, 4))
        else:
            app.agent_intro.pack_forget()
    _chat_history_for(app, _conversation_key(app))
    previous = getattr(app, "agent_view_subject", None)
    if subject is not None:
        app.agent_view_subject = subject
    if subject is not None and previous is not None and subject != previous and not app.agent_running:
        app.agent_context = app.agent_result = None
        _sync_reexport(app)
        _clear(app)
    _show_artifacts(app)
    _refresh_send_preview(app, subject)
    owner = getattr(app, "agent_template_subject", None)
    if subject is not None and owner is not None and subject != owner:
        app.agent_template_subject = None
        app.template_var.set("")
        app.period_var.set("both")
        app.unit_var.set("自动")
    app.agent_review_btn.configure(state="normal" if app.scan is not None and not app.busy else "disabled")
    if subject is None:
        _refresh_pending(app)
        app.agent_context_var.set("")
        return
    template = Path(app.template_var.get().strip()).name if app.template_var.get().strip() else "未选模板"
    state = "已配置" if getattr(app, "store", None) and app.store.has_key and app.store.data.get("ai_enabled") else "未启用模型"
    app.agent_context_var.set(f"{getattr(subject, 'name', '')} · {subject.year}-{subject.month:02d} · "
                              f"{template} · {state}")
    _refresh_pending(app)


def _results_digest(results):
    """TB 结果摘要；运行线程读普通属性，不触碰 Tk 变量。"""
    try:
        from hashlib import sha256
        parts = [(item.target.id, item.status, bool(item.selected), str(item.amount),
                  tuple(item.source_ids)) for item in (results or [])]
        return sha256(repr(parts).encode("utf-8")).hexdigest()[:16]
    except (AttributeError, TypeError, ValueError):
        return ""


def _snapshot(app):
    """底稿任务不依赖 TB 模板；TB 任务才在 start 中要求模板存在。"""
    subject = app.loaded_subject
    raw = app.template_var.get().strip()
    template = Path(raw) if raw else None
    digest = fields.file_digest(template) if template and template.is_file() else ""
    return agent_module.ProjectSnapshot(
        subject=subject, rows=tuple(app.rows), subject_label=app._subject_label(),
        template_path=str(template) if template else "", unit=app.unit_var.get(),
        periods=app._periods(),
        scan=app.scan, results=tuple(dataclasses.replace(item, sources=list(item.sources)) for item in app.results),
        paper_library=tuple(app.paper_library),
        install_path=app.install_var.get().strip(), evidence_root=getattr(app, "evidence_root", ""),
        prepared_by=getattr(app, "prepared_by", ""), reviewed_by=getattr(app, "reviewed_by", ""),
        app_revision=app._context_revision, ledger_digest=ledger_digest(app.rows or []),
        template_digest=digest, results_digest=_results_digest(app.results),
    )


def _current_fingerprint(app):
    raw = app.template_var.get().strip()
    template = str(Path(raw)) if raw else ""
    try:
        digest = fields.file_digest(template) if template and Path(template).is_file() else ""
    except OSError:
        digest = ""
    return (app._context_revision, ledger_digest(app.rows or []), digest, template,
            _results_digest(app.results))


def start(app, objective, *, local_output=None, chat_user=""):
    if app.busy or app.agent_running:
        _append_message(app, "sys", "当前任务尚未完成，请先停止或等待。")
        return
    if getattr(app, "store", None) is None or not app.store.has_key or not app.store.data.get("ai_enabled"):
        _append_message(app, "agent", "还没有启用模型。请先在「模型设置」输入 DeepSeek API Key 并启用。")
        return
    if not app.rows or app.loaded_subject is None:
        _append_message(app, "agent", "还没有读取账套。请先在对话中读取科目余额。")
        return
    try:
        objective, source, output = agent_paths.local_paths(objective)
        output = output or local_output
        if output is not None and (output.is_file() or output.suffix.lower() in {".xlsx", ".xlsm"}):
            raise ValueError("请在聊天中指定保存目录。文件名可在导出确认时填写。")
    except (OSError, ValueError) as exc:
        _append_message(app, "warning", str(exc))
        return
    stages, indexes = _infer_request(objective, app.paper_library)
    if stages and not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "当前为只读模式，不能制作或导出文件。")
    if "papers" in stages:
        if not indexes:
            _ask_paper_intent(app, (_conversation_key(app), objective, (), "which"),
                              _ASK_PROJECT, "需要报表项目")
            return
        missing = [index for index in indexes if audit_index.find(app.paper_library, index) is None]
        if missing:
            _append_message(app, "agent", f"找不到报表项目 {'、'.join(missing)}。请核对索引后再发送。")
            app.agent_state_var.set("需要核对报表项目")
            return
    if source is not None:
        if "tb" not in stages and "papers" not in stages:
            _append_message(app, "agent", "请说明要用这个路径制作 TB、复核 TB，还是制作哪一册底稿。")
            return
        try:
            candidates = agent_paths.template_candidates(source)
        except (OSError, ValueError) as exc:
            _append_message(app, "warning", f"无法读取指定模板位置：{exc}")
            return
        if len(candidates) > 1:
            owner = _conversation_key(app)

            def chosen(value):
                if not value:
                    return
                if _conversation_key(app) != owner:
                    _append_message(app, "warning", "账套或设置已变化，请重新发送任务。")
                    return
                selected = next((item for item in candidates if item.name.casefold() == value.casefold()), None)
                if selected is None:
                    _append_message(app, "warning", "请填写该目录内工作簿的完整文件名。")
                    prompt_question(app, question, options, chosen)
                else:
                    _start_with_template(app, objective, stages, indexes, selected, output, chat_user=chat_user)

            question = f"指定目录内有 {len(candidates)} 个工作簿。这次用哪一个？也可以填写完整文件名。"
            options = tuple(item.name for item in candidates[:6])
            prompt_question(app, question, options, chosen)
            return
        _start_with_template(app, objective, stages, indexes, candidates[0], output, chat_user=chat_user)
        return
    _start_with_template(app, objective, stages, indexes, None, output, chat_user=chat_user)


def _request_scope(objective, stages, has_template):
    scope = {"ledger", "knowledge"}
    tb_mentioned = re.search(r"\bTB\b|试算|审定表", objective, re.I)
    tb_excluded = re.search(r"(?:暂不|不要|不需要|不用|别|不)\s*(?:做|用|检查|复核|核对)?\s*"
                            r"(?:TB\b|试算|审定表|模板)", objective, re.I)
    if has_template and ("tb" in stages or (("papers" in stages or tb_mentioned) and not tb_excluded)):
        scope.add("tb")
    if "papers" in stages:
        scope.update({"journal", "workpaper"})
    return scope


def _start_with_template(app, objective, stages, indexes, selected, output, *, chat_user=""):
    if selected is not None:
        app.agent_template_subject = app.loaded_subject
        app.template_var.set(str(selected))
    template = app.template_var.get().strip()
    has_template = bool(template and Path(template).is_file())
    if "tb" in stages and not has_template:
        app.agent_state_var.set("等待选择 TB 模板")
        _open_tb_template(app, objective, output=output, chat_user=chat_user)
        return
    if "tb" in stages:
        period = _requested_period(objective)
        if period and period != app.period_var.get():
            app.period_var.set(period)
    scope = _request_scope(objective, stages, has_template)
    try:
        snapshot = _snapshot(app)
        client = ai.DeepSeekClient.from_store(app.store)
    except (ValueError, ai.AIError, settings.SettingsError, OSError) as exc:
        _append_message(app, "agent", str(exc))
        return
    objective = agent_module.clean_chat_text(objective, getattr(client, "key", ""))
    config = {"objective": objective, "stages": stages, "report_indexes": indexes,
              "max_steps": 20, "max_tool_calls": 40, "max_model_calls": 12,
              "output_dir": str(output) if output else ""}
    if snapshot.revision() != _current_fingerprint(app):
        _append_message(app, "warning", "账套、模板或 TB 已变化，请重新发送任务。")
        app.agent_state_var.set("来源已变化")
        return
    _launch(app, snapshot, client, stages, scope, objective, indexes, config, chat_user=chat_user)


def _refresh_pending(app):
    if not hasattr(app, "agent_resume_btn"):
        return
    subject = getattr(app, "loaded_subject", None)
    app.agent_has_pending = bool(subject and next(agent_checkpoints.pending_for(subject), None))
    app.agent_resume_btn.configure(state="disabled" if app.busy or app.agent_running else "normal")
    app.agent_arrange()


def _pick_pending(app):
    if app.busy or app.agent_running or app.agent_prompt_active is not None or app.loaded_subject is None:
        return
    pending = list(agent_checkpoints.pending_for(app.loaded_subject))
    if not pending:
        _refresh_pending(app)
        return
    if len(pending) == 1:
        _present_pending(app, *pending[0])
        return
    options = {f"{index} · {record['config']['objective'][:50]}": (path, record)
               for index, (path, record) in enumerate(pending[:6], 1)}

    def choose(value):
        selected = options.get(value)
        if selected:
            _present_pending(app, *selected)

    prompt_question(app, "要继续哪一个待办任务？", tuple(options), choose)


def _present_pending(app, path, record):
    state = record["state"]
    app.agent_state_var.set("等待你回答 · 进度已保存")

    def answered(answer):
        if not answer:
            return
        if len(answer) > 2000:
            _append_message(app, "warning", "请将答复控制在 2000 字以内。")
            _present_pending(app, path, record)
            return
        if state["kind"] == "template":
            if answer in {"更换模板", "更换账套", "去工作台更换账套"}:
                _append_message(app, "agent", "请选择正确的账套或发送新的模板路径，再开始该任务。旧进度仍可在待办中查看。")
                if answer != "更换模板":
                    workspace.navigate(app, "agent")
                else:
                    suggest(app, record["config"]["objective"].replace("〔本地路径〕", "").strip())
                return
            if answer not in state["options"] and not re.fullmatch(
                    r"(?:确认)?借(?:用)?(?:模板)?格式[，,\s]*(?:(?:按|用)当前账套(?:继续|填(?:写|列)?(?:期初|期末)?)?)?[。.]?", answer):
                _append_message(app, "warning", "请确认是否借用格式，并按当前账套继续。")
                _present_pending(app, path, record)
                return
            requested = _requested_period(answer)
            if requested and record["identity"]["periods"] != (["opening", "ending"] if requested == "both" else [requested]):
                _append_message(app, "warning", "你的答复改变了填列期间。请带上模板路径和新期间重新发起任务。")
                return
        if state["kind"] == "budget" and not re.fullmatch(r"(?:确认)?继续(?:本次)?(?:任务)?[。.]?", answer):
            _append_message(app, "warning", "如需批准下一段模型预算，请选择「继续任务」。")
            _present_pending(app, path, record)
            return
        _resume_pending(app, path, record, answer)

    store = getattr(app, "store", None)
    preview = _scope_preview(app, set(record["scope"]), history=False) if (
        store and store.has_key and store.data.get("ai_enabled")) else None
    prompt_question(app, state["question"], state["options"], answered, cancel_text="稍后处理",
                    send_preview=preview)


def _resume_pending(app, path, record, answer):
    if not permissions.policy(app).allow("create"):
        return _append_message(app, "warning", "只读模式下不能生成文件或续跑写入任务。")
    if app.busy or app.agent_running:
        return
    identity, config = record["identity"], record["config"]
    if app.loaded_subject is None or dataclasses.asdict(app.loaded_subject) != identity["subject"]:
        _append_message(app, "warning", "请先在对话中读取该任务的账套与期间，再继续。")
        return
    try:
        if ledger_digest(app.rows) != identity["ledger_digest"]:
            raise ValueError("待办任务的账套余额已变化，请重新复核后发起任务。")
        raw_template = app.template_var.get().strip()
        if raw_template and Path(raw_template) != Path(identity["template"]):
            raise ValueError("当前选择了不同的模板，请重新选回待办任务的模板，或发起新任务。")
        if app.results and _results_digest(app.results) != record["initial_results_digest"]:
            raise ValueError("当前 TB 已重新复核，请重新发起任务以使用新结果。")
        template = identity["template"]
        if template and fields.file_digest(template) != identity["template_digest"]:
            raise ValueError("待办任务的模板内容已变化，请重新核对后发起任务。")
        client = ai.DeepSeekClient.from_store(app.store)
        app.agent_template_subject = app.loaded_subject if template else None
        periods = identity["periods"]
        for variable, value in ((app.template_var, template), (app.unit_var, identity["unit"]),
                                (app.period_var, "both" if len(periods) == 2 else periods[0])):
            if variable.get() != value:
                variable.set(value)
        snapshot = _snapshot(app)
    except (OSError, ValueError, AttributeError, ai.AIError, settings.SettingsError) as exc:
        _append_message(app, "warning", f"当前无法继续待办任务：{exc}")
        return
    stages, indexes, scope = config["stages"], config["report_indexes"], set(record["scope"])
    answer = agent_paths.without_paths(answer)
    _append_message(app, "me", answer)

    if snapshot.revision() != _current_fingerprint(app):
        _append_message(app, "warning", "账套、模板或 TB 已变化。请重新打开待办核对。")
        return
    _launch(app, snapshot, client, stages, scope, config["objective"], indexes, config,
            continuation=(path, record, answer))


def _launch(app, snapshot, client, stages, scope, objective, indexes, config, *, continuation=None, chat_user=""):
    if app.busy or app.agent_running:
        return
    policy = permissions.policy(app)
    workflow = policy.guidance(objective) if hasattr(policy, "guidance") else ""
    if workflow and not messagebox.askyesno("发送项目流程", f"{client.base_url} · {client.model}" + workflow, parent=app):
        return _append_message(app, "sys", "未发送流程，已取消。")
    evidence_rows = {}
    evidence_gap = ""
    if "papers" in stages and indexes:
        try:
            from . import evidence_ui
            evidence_rows = {index: evidence_ui.paper_rows(app, index) for index in indexes}
        except Exception:
            evidence_gap = agent_tools.EVIDENCE_READ_GAP
    def current_fingerprint():
        # 只读普通 Python 属性；不要在运行线程里调 Tk 变量。
        try:
            disk_template = fields.file_digest(snapshot.template_path)
        except OSError:
            disk_template = ""
        return (app._context_revision, snapshot.ledger_digest, disk_template,
                snapshot.template_path, _results_digest(app.results))

    context = snapshot.context(
        objective=objective, stages=stages, report_indexes=indexes,
        output_dir=config.get("output_dir", ""),
        allowed_scope=scope, current_fingerprint=current_fingerprint,
        evidence_rows=evidence_rows,
        max_steps=config["max_steps"], max_tool_calls=config["max_tool_calls"],
        max_model_calls=config["max_model_calls"])
    if evidence_gap:
        context.add_gap(evidence_gap)
        _append_message(app, "warning", evidence_gap)
    if "tb" not in scope:
        context.template_path, context.scan, context.results = "", None, []
    if not continuation and getattr(app.store, "path", None):
        db, project, thread = memory_store.current(app)
        history = db.context(project, thread, objective)
        archived_turns = memory_store.pairs(history)
        if archived_turns and db.destination(project, thread) != client.base_url:
            if not messagebox.askyesno("确认项目历史发送范围",
                    f"{client.base_url} · {client.model}\n本轮将携带 {len(archived_turns)} 轮项目对话，可能含客户和金额。", parent=app):
                return _append_message(app, "sys", "未发送历史记录，已取消。")
    else:
        archived_turns = None
    app.agent_context = context
    app.agent_result = None
    app.agent_events = []
    _render_scope(app, scope)
    _reset_meters(app, context)
    app.agent_running = True
    app.agent_stop_btn.pack(side="right", padx=6)
    app.agent_stop_btn.configure(state="normal")
    _sync_reexport(app)
    _show_artifacts(app, context)
    app._set_busy(True, f"{brand.AGENT_NAME} 正在处理任务…")
    app.agent_state_var.set("运行中")
    _live_status(app, "正在准备本次核查…")

    def current_run():
        return app.agent_runtime is runtime and app._context_revision == snapshot.app_revision

    def show_event(event):
        if current_run():
            _on_event(app, event)

    run_id = continuation[1]["run_id"] if continuation else datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    checkpoint = continuation[0] if continuation else None
    checkpoint_record = continuation[1] if continuation else {}
    exports = dict(checkpoint_record.get("pending_exports", {}))
    audit_errors = []

    def audit(event, payload):
        error = _audit(app, event, {**payload, "run_id": run_id})
        if error and not audit_errors:
            audit_errors.append(error)

    def save_pause(state):
        return agent_checkpoints.save(run_id, config, context, state, target=checkpoint, exports=exports)

    def checkpoint_export(key, phase, target):
        agent_checkpoints.track_export(checkpoint, checkpoint_record, context, exports, key, phase, target)

    chat_turns = () if continuation else _chat_history_for(app, (snapshot.subject, snapshot.app_revision))
    if archived_turns is not None:
        chat_turns = archived_turns
    runtime = agent_module.AgentRuntime(
        client, agent_tools.build_registry(include_papers="papers" in stages,
                                           include_tb="tb" in scope, write_tb="tb" in stages), context,
        emit=lambda event: app._post(lambda: show_event(event)),
        approve=lambda request: _ask_approval(app, request) if current_run() else agent_module.ApprovalDecision(False),
        audit=audit,
        save_pause=save_pause,
        export_checkpoint=checkpoint_export if continuation else None, chat_turns=chat_turns,
        archived=bool(getattr(app.store, "path", None)),
        preflight=(lambda: agent_tools.check_template_identity(context)) if "tb" in scope and stages else None)
    runtime.permissions = policy
    runtime.workflow = workflow
    app.agent_runtime = runtime
    app.agent_run_id = run_id
    _set_run_record(app, None)
    app.after(1000, lambda: _tick(app, runtime))
    _start_hang_trace(app)

    def work():
        claimed = False
        try:
            if continuation:
                path, record, answer = continuation
                with agent_checkpoints.claim(path, record):
                    claimed = True
                    agent_checkpoints.restore(record, context)
                    result = runtime.run(record["state"], answer)
                    if result.status == "done":
                        try:
                            runtime.completed_run_record = _save_run_record(app, result, config, run_id)
                        except (OSError, TypeError, ValueError) as exc:
                            result = runtime._result("error", "任务产物已生成，待办保留供继续保存运行记录。", str(exc))
                        else:
                            try:
                                path.unlink(missing_ok=True)
                            except OSError:
                                pass  # 待办列表会根据已完成的运行记录隐藏此进度。
            else:
                if not stages and "ledger" in scope and agent_tools.is_company_overview(objective):
                    context.ensure_current()
                    context.ledger_overview = agent_tools.company_overview(context.rows, context.paper_library)
                result = runtime.run()
        except agent_module.StaleContextError as exc:
            result = runtime._result("stale", str(exc), str(exc))
        except (OSError, ValueError, KeyError) as exc:
            result = runtime._result("error", "无法读取待办任务进度。", str(exc))
        except Exception as exc:
            result = runtime._result("error", "本次运行失败，未完成部分见运行记录。",
                                     f"{type(exc).__name__}: {exc}"[:500])
        if continuation and not getattr(runtime, "completed_run_record", None):
            runtime.skip_run_record = not claimed
            runtime.resume_attempt_id = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        app._post(lambda: _finish(app, runtime, result, context, config, run_id, audit_errors, chat_user=chat_user))

    threading.Thread(target=work, daemon=True).start()


def stop(app):
    if getattr(app, "general_cancel", None):
        app.general_cancel.set()
        stream = getattr(app, "general_stream", None)
        if stream is not None and stream.get("client") is not None:
            stream["client"].abort()
        return
    runtime = getattr(app, "agent_runtime", None)
    if runtime is not None:
        runtime.cancel()
        app.agent_state_var.set("正在停止；等待当前本地写入结束…")
        _live_status(app, "正在停止…")
    # 正在等确认/回答的运行线程立即放行（按拒绝处理），不再空等超时。
    for pending in list(getattr(app, "agent_pending", ())):
        pending.setdefault("decision", agent_module.ApprovalDecision(False, note="用户停止本次运行"))
        pending["event"].set()
    try:
        _dismiss_prompt(app)
    except (AttributeError, tk.TclError):
        pass
    if runtime is not None:
        try:
            app.after(10_000, lambda: _detach_if_stuck(app, runtime))
        except (AttributeError, tk.TclError):
            pass


def _detach_if_stuck(app, runtime):
    """停止 10 秒后后台步骤仍未返回（如正在读写大文件）：先解锁界面，结果到了再补报。"""
    if not getattr(app, "agent_running", False) or getattr(app, "agent_runtime", None) is not runtime:
        return
    app.agent_runtime = None
    _stop_hang_trace(app)
    app.agent_running = False
    app._set_busy(False)
    app.agent_start_btn.configure(state="normal")
    app.agent_stop_btn.configure(state="disabled")
    app.agent_stop_btn.pack_forget()
    _live_status(app)
    app.agent_state_var.set("已停止；后台步骤仍在收尾")
    _append_message(app, "warning", "已停止。当前本地步骤还没结束，结束后会在这里补报结果；可以开始新的任务。")


def _hang_trace_path():
    """源码运行时把卡顿现场写到项目 local-data（已被 .gitignore 排除），发布版不写。"""
    root = Path(__file__).resolve().parents[1]
    return root / "local-data" / "agent-hang.txt" if (root / ".git").exists() else None


def _start_hang_trace(app):
    path = _hang_trace_path()
    if path is None:
        return
    try:
        import faulthandler
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("w", encoding="utf-8")
        stream.write(f"run {getattr(app, 'agent_run_id', '')} started {datetime.now():%H:%M:%S}\n")
        stream.flush()
        faulthandler.dump_traceback_later(60, repeat=True, file=stream)
        app.agent_hang_stream = stream
    except (OSError, ValueError, RuntimeError):
        app.agent_hang_stream = None


def _stop_hang_trace(app):
    stream = getattr(app, "agent_hang_stream", None)
    if stream is None:
        return
    try:
        import faulthandler
        faulthandler.cancel_dump_traceback_later()
        stream.close()
    except (OSError, ValueError, RuntimeError):
        pass
    app.agent_hang_stream = None


def _on_event(app, event):
    app.agent_events.append(event)
    context = getattr(app, "agent_context", None)
    _update_meters(app, context)
    if event.kind == "tool_result" and context is not None:
        # 产物随写随显示，不等整次运行结束。
        _show_artifacts(app, context)
    if event.kind in {"thinking", "progress", "tool"}:
        title = event.title
        if event.kind == "thinking":
            calls = sum(item.kind == "thinking" for item in app.agent_events)
            title = f"等待模型回复 · 第 {calls} 轮"
        app.agent_state_var.set(title.partition("：")[0] if event.kind == "tool" else title)
        _live_status(app, title)
        return
    if event.kind not in {"tool", "tool_result", "model_request", "answer", "thought"}:
        detail = str(event.detail or "")
        detail = detail if len(detail) <= 40 else detail[:40] + "…"
        app.agent_state_var.set(event.title + ((" · " + detail) if detail else ""))


def _audit(app, event, payload):
    if getattr(app, "audit", None) is None:
        return "审计日志不可用，未能留痕。"
    try:
        app.audit.append(event, **(payload or {}))
    except Exception as exc:
        return f"审计日志写入失败（{app.audit.path}）：{type(exc).__name__}: {exc}"


def _save_run_record(app, result, config, run_id):
    target = agent_checkpoints.data_dir() / "runs" / f"{run_id}.json"
    record = {"run_id": run_id, "config": config, "result": result.as_dict()}
    agent_checkpoints.write_json(target, record)
    return target


def _set_run_record(app, record):
    app.agent_run_record = record
    button = getattr(app, "agent_record_btn", None)
    if button is not None:
        if record:
            button.pack(anchor="w", pady=(6, 0))
        else:
            button.pack_forget()


def _open_run_record(app):
    if app.agent_run_record:
        try:
            os.startfile(str(app.agent_run_record))
        except OSError as exc:
            _append_message(app, "warning", f"无法打开运行记录：{exc}")


def _finish(app, runtime, result, context, config, run_id, audit_errors=(), *, chat_user=""):
    paused = getattr(result, "status", None) == "needs_input"
    record, record_error = getattr(runtime, "completed_run_record", None), ""
    if not paused and record is None and not getattr(runtime, "skip_run_record", False):
        try:
            record = _save_run_record(app, result, config, getattr(runtime, "resume_attempt_id", run_id))
        except (OSError, TypeError, ValueError) as exc:
            record_error = f"运行记录保存失败（{agent_checkpoints.data_dir() / 'runs'}）：{type(exc).__name__}: {exc}"
    same_source = app._context_revision == context.snapshot.app_revision
    if app.agent_runtime is not runtime:
        if not app.agent_running and app.agent_context is context and same_source:
            _set_run_record(app, record)
            app.agent_result = result
            _show_artifacts(app, context)
            _set_gaps(app, result.gaps)
            _show_delivery(app, len(result.artifacts))
            for error in (*audit_errors, record_error):
                if error:
                    _append_message(app, "warning", error)
            _sync_reexport(app)
        return
    _stop_hang_trace(app)
    app.agent_runtime = None
    app._set_busy(False)
    app.agent_running = False
    app.agent_start_btn.configure(state="normal")
    app.agent_stop_btn.configure(state="disabled")
    app.agent_stop_btn.pack_forget()
    _live_status(app)
    _refresh_pending(app)
    if not same_source:
        app.agent_context = app.agent_result = None
        _show_artifacts(app)
        _sync_reexport(app)
        _set_gaps(app, [])
        app.agent_state_var.set("来源已变化")
        _append_message(app, "warning", "来源已变化，请重新发送任务。")
        return
    _expression(app, "happy" if result.status == "done" else "surprise")
    app.agent_result = result
    _set_run_record(app, record)
    _show_artifacts(app, context)
    for error in audit_errors:
        _append_message(app, "warning", error)
    _update_meters(app, context)
    _sync_reexport(app)
    gaps = list(result.gaps)
    if context.scan is not None and result.status in {"needs_input", "error", "partial", "done"}:
        remaining = agent_tools._pending(context, 1)[1]
        if remaining:
            gaps.append(f"TB 有 {remaining} 个字段待复核。")
    if not gaps and result.status in {"error", "needs_input"}:
        gaps.append("任务尚未完成全部核对。")
    _set_gaps(app, gaps)
    if paused:
        path = runtime.pending_path
        try:
            waiting = agent_checkpoints.load(path)
            _present_pending(app, path, waiting)
        except (OSError, ValueError, KeyError) as exc:
            app.agent_state_var.set("待办进度不可读")
            _append_message(app, "warning", f"无法打开待办任务：{exc}")
        return
    if (result.status in {"done", "partial", "blocked"} and context.scan is not None
            and not getattr(runtime, "resume_attempt_id", None)):
        if context.snapshot.revision() == _current_fingerprint(app):
            app.scan = context.scan
            app.results = list(context.results)
            context.revision_at_start = _current_fingerprint(app)
            app.scan_state.set(f"{len(app.results)} 个字段 · {context.scan.unit}")
            app._refresh_tree()
    state = {"done": "已完成", "partial": "部分完成", "cancelled": "已停止", "error": "执行中断",
             "stale": "来源已变化", "blocked": "受阻"}.get(result.status, result.status)
    # 右侧只放一句状态；完整答复只在对话里出现一次，正文不整段标红。
    state_label = "底稿草稿已导出" if result.status == "done" and any(
        item.get("kind") == "workpaper" for item in result.artifacts) else state
    if "tb" in config.get("stages", ()) and any(item.get("kind") == "tb" for item in result.artifacts):
        state_label += " · TB 副本已导出"
    app.agent_state_var.set(state_label + (f" · 缺口 {len(gaps)} 项" if gaps else ""))
    summary = str(result.summary or "").strip()
    for prefix in ("部分完成：", "部分完成。"):
        if summary.startswith(prefix):
            summary = summary[len(prefix):].lstrip()
    if not summary and result.status != "done":
        summary = result.error or "。".join(result.gaps[:2]) or state
    if summary:
        _append_message(app, "agent", summary)
        if chat_user and result.status in {"done", "partial"}:
            _remember_chat_turn(app, chat_user, summary, getattr(runtime.client, "key", ""),
                                getattr(runtime.client, "base_url", ""))
    _show_delivery(app, len(result.artifacts))
    if not record and record_error:
        _append_message(app, "warning", record_error)
    try:
        app.agent_input.focus_set()
    except tk.TclError:
        pass


def _ask_approval(app, request):
    pending = {"event": threading.Event(), "decision": agent_module.ApprovalDecision(False)}
    _track(app, pending)

    def done(decision):
        if decision.approved:
            _live_status(app, "正在写入文件…" if request.kind == "write" else "正在继续核查…")
        pending["decision"] = decision
        pending["event"].set()

    def show():
        if pending["event"].is_set():
            return
        try:
            app.agent_state_var.set(request.title)
            _live_status(app)
            prompt_approval(app, request, done)
        except Exception as exc:  # 面板都画不出来时如实拒绝，不让运行线程空等
            note = f"确认面板无法显示：{type(exc).__name__}: {exc}"[:300]
            _append_message(app, "warning", note)
            done(agent_module.ApprovalDecision(False, note=note))

    app._post(show)
    try:
        if not pending["event"].wait(600):
            app._post(lambda: (_dismiss_prompt(app), _on_event(app, agent_module.AgentEvent(
                0, datetime.now().astimezone().isoformat(timespec="seconds"),
                "warning", "确认超时", "未在 10 分钟内确认，已拒绝写入"))))
            return agent_module.ApprovalDecision(False, note="确认超时")
        return pending["decision"]
    finally:
        _untrack(app, pending)


# ---------- 对话页内的确认/提问面板 ----------

def _enqueue_prompt(app, render):
    """同一时间只显示一个确认；后来的排队，前一个处理完再显示。"""
    if getattr(app, "agent_prompt_active", None) is None:
        app.agent_prompt_active = render
        render()
    else:
        app.agent_prompt_queue.append(render)


def _close_prompt(app):
    if getattr(app, "agent_question_submit", None) is not None and hasattr(app, "agent_composer"):
        app.agent_composer.grid()
    panel = app.agent_prompt
    if getattr(app, "local_question", False):
        app.local_question = False
        app.agent_input_hint.configure(text=app.original_hint)
        _refresh_send_preview(app, app.loaded_subject)
    for child in panel.winfo_children():
        child.destroy()
    panel.grid_remove()
    app.agent_prompt_active = None
    app.agent_question_submit = None
    if app.agent_prompt_queue:
        render = app.agent_prompt_queue.pop(0)
        app.agent_prompt_active = render
        render()


def _dismiss_prompt(app):
    """停止或超时：收起面板并丢弃排队的确认（等待方已按拒绝放行）。"""
    if not hasattr(app, "agent_prompt"):
        return
    app.agent_prompt_queue = []
    _close_prompt(app)


def _open_prompt(app, *, border=ACC, notify=True):
    """显示面板并把注意力带过来：切到 Agent 页、窗口置前、提示音。"""
    panel = app.agent_prompt
    for child in panel.winfo_children():
        child.destroy()
    panel.configure(highlightbackground=border, highlightcolor=border)
    panel.grid()
    arrange = getattr(app, "agent_arrange", None)
    if arrange is not None:
        arrange(show_chat=True)
    try:
        if getattr(app, "active_page", "agent") != "agent":
            workspace.navigate(app, "agent")
        if notify:
            app.deiconify()
            app.lift()
            app.bell()
    except tk.TclError:
        pass
    if arrange is None:
        body = tk.Frame(panel, bg=CARD)
        body.pack(fill="x", padx=16, pady=12)
        return body

    area = layout.scroll_host(panel, bg=CARD)
    area.canvas.configure(width=1, height=1)
    area.pack(fill="x", padx=16, pady=12)
    outer = panel.master

    def fit(_event=None):
        limit = min(theme.px(app, 360), max(theme.px(app, 120), int(outer.winfo_height() * 0.54)))
        area.canvas.configure(height=min(limit, area.body.winfo_reqheight()))

    def wrap(event):
        for child in area.body.winfo_children():
            columns = child.winfo_children() if child.winfo_class() == "Frame" else (child,)
            for widget in columns:
                if widget.winfo_class() in {"Label", "Button"} and int(widget.cget("wraplength")):
                    offset = 36 if widget.winfo_class() == "Button" else 0
                    if widget.winfo_manager() == "grid":
                        offset = 120
                    widget.configure(wraplength=max(50, event.width - theme.px(app, offset)))

    area.body.bind("<Configure>", fit, add="+")
    area.canvas.bind("<Configure>", wrap, add="+")
    on_resize = outer.bind("<Configure>", fit, add="+")
    area.bind("<Destroy>", lambda event: outer.unbind("<Configure>", on_resize)
              if event.widget is area else None, add="+")
    area.after_idle(fit)
    return area.body


def prompt_approval(app, request, on_done):
    """在对话页里请求写入确认；结果通过 on_done(ApprovalDecision) 返回。"""

    def render():
        body = _open_prompt(app)
        path_var = tk.StringVar(master=app, value=request.default_path or "")
        auto_var = tk.BooleanVar(master=app, value=False)
        _label(body, request.title, fg=TX, size=11, weight="bold").pack(anchor="w")
        _label(body, request.summary, fg=SEC, wrap=theme.px(app, 640)).pack(anchor="w", pady=(4, 6))
        for key, value in request.details or ():
            if key in {"工具", "默认输出"}:
                continue
            _label(body, f"{key}：{value}", fg=SEC, wrap=theme.px(app, 640)).pack(anchor="w", pady=1)
        if request.kind == "write":
            row = tk.Frame(body, bg=CARD)
            row.pack(fill="x", pady=(10, 0))
            row.columnconfigure(1, weight=1)
            _label(row, "保存到").grid(row=0, column=0, sticky="w")
            ttk.Entry(row, textvariable=path_var).grid(row=0, column=1, sticky="ew", padx=6)

            def choose():
                current = Path(path_var.get().strip()) if path_var.get().strip() else None
                path = filedialog.asksaveasfilename(
                    parent=app, title="选择输出文件",
                    initialdir=str(current.parent) if current else None,
                    initialfile=current.name if current else None,
                    defaultextension=current.suffix if current else ".xlsx",
                    filetypes=[("Excel 工作簿", "*.xlsx *.xlsm"), ("所有文件", "*.*")])
                if path:
                    path_var.set(path)

            ttk.Button(row, text="选择…", command=choose).grid(row=0, column=2)
            _label(body, "此位置不可写时会尝试本账号的备用目录，最后尝试临时目录。",
                   fg=SEC, wrap=theme.px(app, 450)).pack(anchor="w", pady=(5, 0))
            if request.allow_auto:
                ttk.Checkbutton(body, text="本次运行同类写入不再询问", variable=auto_var,
                                style="Card.TCheckbutton").pack(anchor="w", pady=(8, 0))
        buttons = tk.Frame(body, bg=CARD)
        buttons.pack(fill="x", pady=(12, 0))

        def finish(decision):
            _close_prompt(app)
            on_done(decision)

        def approve():
            path = path_var.get().strip()
            if request.kind == "write" and not path:
                choose()
                path = path_var.get().strip()
                if not path:
                    return
            finish(agent_module.ApprovalDecision(True, path, auto_var.get()))

        allow = ttk.Button(buttons, text="允许并继续", style="Accent.TButton", command=approve)
        allow.pack(side="right")
        ttk.Button(buttons, text="拒绝",
                   command=lambda: finish(agent_module.ApprovalDecision(False, note="用户拒绝"))).pack(
            side="right", padx=8)

        def halt():
            finish(agent_module.ApprovalDecision(False, note="用户停止本次运行"))
            try:
                stop(app)
            except Exception:
                pass

        ttk.Button(buttons, text="停止本次运行", style="CardQuiet.TButton", command=halt).pack(side="left")
        allow.focus_set()

    _enqueue_prompt(app, render)


def prompt_question(app, question, options, on_done, *, cancel_text="取消", send_preview=None, notify=True):
    """在对话页里回答 Agent 的提问；取消返回 None。"""

    def render():
        if notify and hasattr(app, "agent_composer"):
            app.agent_composer.grid_remove()
        body = _open_prompt(app, border=BORDER, notify=notify)
        answer = tk.StringVar(master=app, value="")
        _label(body, question, fg=TX, size=12, wrap=theme.px(app, 640)).pack(fill="x")
        if send_preview:
            host, description = send_preview
            preview = _label(body, description, fg=TX, size=11, wrap=theme.px(app, 640))

            def toggle_preview():
                if preview.winfo_manager():
                    preview.pack_forget()
                else:
                    preview.pack(fill="x", after=scope)

            scope = ttk.Button(body, text=f"{host} · 发送范围", style="CardQuiet.TButton",
                               command=toggle_preview)
            scope.pack(anchor="w", pady=(4, 0))

        def finish(value):
            _close_prompt(app)
            on_done(value)

        def submit(value):
            if value.strip():
                finish(value.strip())

        compact = not notify and sum(len(v) + 3 for v in options) <= 28
        if compact:
            actions = tk.Frame(body, bg=CARD)
            actions.pack(fill="x", pady=(12, 0))
        for option in options[:6]:
            if compact:
                theme.Action(actions, option, lambda value=option: finish(value)).pack(side="left", padx=(0, 8))
                continue
            button = tk.Button(body, text=option, anchor="w", justify="left", cursor="hand2",
                               bg=theme.SURFACE_ALT, fg=TX, activebackground=theme.ACCENT_SOFT,
                               activeforeground=TX, relief="flat", bd=0, highlightthickness=1,
                               highlightbackground=BORDER, highlightcolor=ACC, font=theme.font(10),
                               wraplength=theme.px(app, 600), padx=12, pady=6,
                               command=lambda value=option: finish(value))
            button.pack(fill="x", pady=(6, 0))
            button.bind("<Return>", lambda _event, item=button: item.invoke())

        if not notify:
            app.local_question = True
            app.original_hint = app.agent_input_hint.cget("text")
            app.agent_input_hint.configure(text="在这里回复，按 Enter 继续…")
            def reply(value):
                if value in (None, "稍后处理", "稍后", "暂停"):
                    finish(None)
                else:
                    submit(value)

            app.agent_question_submit = reply
            theme.Action(actions if compact else body, cancel_text, lambda: finish(None),
                         quiet=True).pack(side="right", pady=(0 if compact else 6, 0))
            _refresh_send_preview(app, app.loaded_subject)
            app.agent_input.focus_set()
            return

        panel = app.agent_prompt
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x")
        line = tk.Frame(panel, bg=CARD)
        line.pack(fill="x", padx=16, pady=(10, 12))
        _label(line, "你的回复").pack(anchor="w", pady=(0, 4))
        controls = tk.Frame(line, bg=CARD)
        controls.pack(fill="x")
        entry = ttk.Entry(controls, textvariable=answer)
        entry.pack(side="left", fill="x", expand=True)
        entry.bind("<Return>", lambda _event: submit(answer.get()))
        entry.bind("<Escape>", lambda _event: finish(None))
        ttk.Button(controls, text="回复", style="Accent.TButton",
                   command=lambda: submit(answer.get())).pack(side="right", padx=(8, 0))
        ttk.Button(controls, text=cancel_text, style="CardQuiet.TButton",
                   command=lambda: finish(None)).pack(side="right", padx=(8, 0))
        app.agent_question_submit = submit
        entry.focus_set()

    _enqueue_prompt(app, render)


def _track(app, pending):
    if not hasattr(app, "agent_pending"):
        app.agent_pending = []
    app.agent_pending.append(pending)


def _untrack(app, pending):
    try:
        app.agent_pending.remove(pending)
    except (AttributeError, ValueError):
        pass


def _selected_artifact(app):
    selected = app.agent_artifacts.selection()
    artifacts = app.agent_project_artifacts.get(app.loaded_subject, {})
    if not selected:
        return next(reversed(artifacts.values()), None)
    return artifacts.get(selected[0])


def _open_artifact(app):
    artifact = _selected_artifact(app)
    if artifact:
        try:
            os.startfile(artifact["path"])
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc), parent=app)


def _open_folder(app):
    artifact = _selected_artifact(app)
    if artifact:
        try:
            os.startfile(str(Path(artifact["path"]).parent))
        except OSError as exc:
            messagebox.showerror("无法打开", str(exc), parent=app)
