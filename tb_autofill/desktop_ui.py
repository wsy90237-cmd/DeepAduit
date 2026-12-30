"""One-window desktop task panel. Keep window data out of ordinary chat history."""
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from . import ai, desktop, dialogs, permissions, settings, theme, workspace_tools


def show(app, task=""):
    if sys.platform != "win32":
        return dialogs.showinfo("操控电脑", "目前仅支持 Windows。", parent=app)
    existing = getattr(app, "desktop_panel", None)
    if existing is not None and existing.winfo_exists():
        if task and existing.cancel is None:
            existing.task.delete(0, "end")
            existing.task.insert(0, task)
        existing.lift()
        return existing
    win = app.desktop_panel = tk.Toplevel(app, bg=theme.PAPER)
    win.title("操控电脑")
    win.transient(app)
    theme.fit_window(win, 650, 540, min_width=530, min_height=450)
    body = tk.Frame(win, bg=theme.PAPER)
    body.pack(fill="both", expand=True, padx=24, pady=20)

    def label(text, heading=False):
        tk.Label(body, text=text, bg=theme.PAPER, fg=theme.INK if heading else theme.MUTED,
                 font=theme.font(15, weight="bold") if heading else theme.font(10),
                 anchor="w", justify="left", wraplength=theme.px(win, 520)).pack(fill="x", pady=(0, 8))

    label("操控电脑", True)
    label("只操作你选择的窗口。每次发送控件信息、点击或替换内容前都会请你确认。")
    row = tk.Frame(body, bg=theme.PAPER)
    row.pack(fill="x", pady=(4, 12))
    combo = win.targets = ttk.Combobox(row, state="readonly", font=theme.font(10))
    combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
    entry = win.task = ttk.Entry(body, font=theme.font(11))
    entry.insert(0, task)
    entry.pack(fill="x", ipady=5, pady=(0, 8))
    label("本地指令示例  「点击 查询」「填写 城市=福州」。其他任务由当前模型逐步操作，最多 6 步。")
    bar = tk.Frame(body, bg=theme.PAPER)
    bar.pack(side="bottom", fill="x", pady=(12, 0))
    log = win.log = ScrolledText(body, wrap="word", height=5, bd=0, font=theme.font(10),
                                 padx=12, pady=10, bg=theme.SURFACE, fg=theme.INK, state="disabled")
    log.pack(fill="both", expand=True)
    win.cancel = None

    def note(message, clear=False):
        if not win.winfo_exists():
            return
        log.configure(state="normal")
        if clear:
            log.delete("1.0", "end")
        log.insert("end", message + "\n")
        log.see("end")
        log.configure(state="disabled")

    def refresh():
        if win.cancel is not None:
            return
        win.choices = desktop.windows()
        titles = [w.title for w in win.choices]
        combo.configure(values=[w.title if titles.count(w.title) == 1 else f"{w.title}   ·   {w.handle}"
                                for w in win.choices])
        combo.set("")
        note("请选择已打开、未最小化的窗口。可先查看可用控件，不发送给模型。", True)

    def stop():
        if win.cancel is not None:
            win.cancel.set()
            note("正在停止，已执行的操作不会撤销。")

    def close():
        stop()
        win.destroy()

    def start(task):
        from . import agent_ui
        if win.cancel is not None or app.busy or app.agent_running:
            return note("请等当前任务结束。")
        if combo.current() < 0 or not task:
            return note("请选择窗口并写下任务。")
        target = win.choices[combo.current()]
        policy = permissions.policy(app)
        client = None
        if policy.mode == "只读" and task != "查看控件":
            return note("当前只读，请使用「查看控件」。")
        if not desktop.local_command(task):
            try:
                client = ai.DeepSeekClient.from_store(app.store)
            except (ai.AIError, settings.SettingsError, OSError) as exc:
                return note(str(exc))
        cancelled = win.cancel = threading.Event()
        started = time.monotonic()
        combo.configure(state="disabled")
        entry.configure(state="disabled")
        note("正在读取所选窗口…", True)

        def work():
            import comtypes
            comtypes.CoInitialize()
            try:
                ui = desktop.WindowsUI(target)
                return desktop.run(ui, task, policy,
                                   lambda msg: workspace_tools.ask(app, cancelled, msg, title="确认电脑操作"),
                                   cancelled, client, lambda msg: app._post(lambda: note(msg)))
            finally:
                comtypes.CoUninitialize()

        def done(result):
            if client:
                agent_ui._record_model_usage(app, client, ok=not isinstance(result, Exception)
                                             and not cancelled.is_set(), started=started)
            if not win.winfo_exists():
                return
            win.cancel = None
            combo.configure(state="readonly")
            entry.configure(state="normal")
            if cancelled.is_set():
                note("已停止，请检查目标窗口。")
            elif isinstance(result, ImportError):
                note("缺少 Windows 辅助功能组件，请安装项目依赖。")
            elif isinstance(result, ai.AIError):
                note("模型请求失败，请检查连接和工具调用支持。")
            elif isinstance(result, Exception) and not isinstance(result, desktop.DesktopError):
                note("无法继续操作，请检查目标窗口和访问权限。")
            else:
                note(str(result))

        app._async("正在操作所选窗口…", work, done, guard_context=False, on_error=done)

    theme.Action(row, "刷新", refresh, quiet=True).pack(side="right")
    win.inspect = theme.Action(bar, "查看控件", lambda: start("查看控件"), quiet=True)
    win.inspect.pack(side="left")
    win.execute = theme.Action(bar, "开始操作", lambda: start(entry.get().strip()), primary=True)
    win.execute.pack(side="right")
    theme.Action(bar, "停止", stop, quiet=True).pack(side="right", padx=8)
    win.protocol("WM_DELETE_WINDOW", close)
    win.bind("<Escape>", lambda _: stop() if win.cancel else close())
    win.bind("<Destroy>", lambda event: win.cancel.set() if event.widget is win and win.cancel else None)
    refresh()
    return win
