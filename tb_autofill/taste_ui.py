"""本地回答盲选。"""
import secrets
import sqlite3
import tkinter as tk

from . import ai, dialogs, taste, theme

BG, CARD = theme.PAPER, theme.SURFACE


def show(app):
    existing = getattr(app, "taste_window", None)
    if existing and existing.winfo_exists():
        existing.lift()
        return existing
    try:
        votes = taste.Ballots(app.store)
    except (OSError, sqlite3.Error):
        dialogs.showerror("无法打开盲选", "请检查本地偏好目录是否可写。", parent=app)
        return
    win = app.taste_window = tk.Toplevel(app, bg=BG)
    win.title("回答盲选")
    win.transient(app)
    theme.fit_window(win, 800, 530, min_width=650, min_height=500)
    win.bind("<Escape>", lambda event: win.destroy())
    frame = tk.Frame(win, bg=BG)
    frame.pack(fill="both", expand=True, padx=theme.px(win, 26), pady=theme.px(win, 18))

    def label(parent, text, size=10, color=theme.INK, **kw):
        return tk.Label(parent, bg=parent["bg"], text=text, fg=color, justify="left",
                        font=theme.font(size, family="display" if size >= 15 else "body"), **kw)

    def button(parent, text, command, **kw):
        b = theme.Action(parent, text, command, **kw)
        b.pack(side="left", padx=3)
        return b

    def start(title):
        for widget in frame.winfo_children():
            widget.destroy()
        header = tk.Frame(frame, bg=BG)
        header.pack(fill="x")
        label(header, title, 16).pack(side="left")
        return header

    def record(item, choice):
        try:
            votes.vote(item, choice)
        except sqlite3.Error:
            dialogs.showerror("未保存", "记录被占用或已选过，请重新打开盲选。", parent=win)
            return
        render()

    def undo():
        last = votes.history()
        if last:
            votes.undo()
            render(last[0][:4])

    def manage():
        header = start("我的回答偏好")
        menu = tk.Frame(header, bg=BG)
        menu.pack(side="right")
        button(menu, "返回盲选", lambda: render(win.current))
        label(frame, " · ".join(votes.profile()) or "目前没有明显倾向", 11, theme.ACCENT,
              wraplength=theme.px(win, 560)).pack(anchor="w", pady=10)
        label(frame, "每类根据最近 12 次明确选择调整。平局、都不喜欢和跳过不计入。", 9, theme.MUTED).pack(anchor="w")
        footer = tk.Frame(frame, bg=BG)
        footer.pack(side="bottom", pady=8)
        def pause():
            votes.pause(not votes.paused())
            manage()
        def reset():
            if dialogs.askyesno("清空偏好", "将删除全部本地盲选记录，无法撤销。", parent=win):
                votes.sql("DELETE FROM votes")
                render()
        button(footer, "恢复应用" if votes.paused() else "暂停应用", pause)
        button(footer, "清空记录", reset, quiet=True)
        card = theme.RoundCard(frame, pad=theme.px(win, 14))
        card.pack(fill="both", expand=True, pady=14)
        box = tk.Text(card.body, bg=CARD, fg=theme.INK, font=theme.font(10), wrap="char", bd=0,
                      highlightthickness=0, spacing3=6, height=1, width=1)
        theme.grid_tree(box, card.body)
        box.tag_configure("title", foreground=theme.MUTED)
        history = votes.history()
        if not history:
            box.insert("end", "选过的回答会显示在这里。", "title")
        for topic, q, first, second, choice in history:
            box.insert("end", f"{topic}  ·  {q}\n", "title")
            box.insert("end", (first, second, "差不多", "都不喜欢", "跳过")[choice] + "\n\n")
        box.configure(state="disabled")

    def generate():
        if app.busy:
            return dialogs.showinfo("请稍候", "请等当前任务完成。", parent=win)
        try:
            client = ai.DeepSeekClient.from_store(app.store)
        except ai.AIError as exc:
            return dialogs.showerror("无法出题", str(exc), parent=win)
        topic = secrets.choice(list(taste.STYLES))
        prompt = (f"{client.base_url} · {client.model}\n生成一组新的{topic}盲选题，消耗一次模型请求。"
                  "\n只发送场景类别和两种写法的要求，不发送你的选择、历史对话或文件。")
        if not dialogs.askyesno("让模型出题", prompt, parent=win):
            return
        start("正在生成新题…")
        def done(item):
            if win.winfo_exists():
                render(item)
        def failed(exc):
            if win.winfo_exists():
                render(win.current)
                dialogs.showerror("生成失败", "没有得到可用的回答对，请稍后再试。", parent=win)
        app._async("生成盲选题", lambda: taste.fresh(client, topic), done,
                   guard_context=False, on_error=failed)

    def render(item=None):
        history = votes.history()
        item = win.current = item or taste.deal(history)
        header = start("你更喜欢哪种回答？" if item else "内置题已选完")
        menu = tk.Frame(header, bg=BG)
        menu.pack(side="right")
        button(menu, "我的偏好", manage)
        count = sum(row[-1] != taste.SKIP for row in history)
        status = "已暂停应用" if votes.paused() else "下次对话生效"
        label(frame, f"已评 {count} 组   ·   左右随机   ·   仅在本机保存   ·   {status}", 9, theme.MUTED).pack(anchor="w", pady=(4, 10))
        footer = tk.Frame(frame, bg=BG)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        if history:
            button(footer, "撤销上一题", undo, quiet=True)
        button(footer, "让模型出题", generate, quiet=True)
        theme.Action(footer, "完成", win.destroy).pack(side="right")
        if not item:
            label(frame, "可以让模型出新题，或在「我的偏好」里回看选中的回答。", 11).pack(expand=True)
            return
        label(frame, item[1], 13, wraplength=theme.px(win, 575)).pack(anchor="w", pady=(10, 18))
        bar = tk.Frame(frame, bg=BG)
        bar.pack(side="bottom", pady=(12, 0))
        for title, value in (("差不多", taste.TIE), ("都不喜欢", taste.NEITHER), ("跳过", taste.SKIP)):
            button(bar, title, lambda v=value: record(item, v))
        cards = tk.Frame(frame, bg=BG)
        cards.pack(expand=True, fill="both")
        cards.rowconfigure(0, weight=1)
        reverse = secrets.randbelow(2)
        for col, letter in enumerate("AB"):
            side = col ^ reverse
            cards.columnconfigure(col, weight=1, uniform="option")
            card = theme.RoundCard(cards, pad=theme.px(win, 14))
            card.grid(row=0, column=col, sticky="nsew", padx=(0, 7) if not col else (7, 0))
            label(card.body, letter, 15, theme.MUTED).pack(anchor="w", pady=(0, 8))
            choose = theme.Action(card.body, "更喜欢 " + letter, lambda v=side: record(item, v), primary=True)
            choose.pack(side="bottom", anchor="e", pady=(8, 0))
            content = tk.Frame(card.body, bg=CARD)
            content.pack(fill="both", expand=True)
            body = tk.Text(content, width=1, height=1, bg=CARD, fg=theme.INK, bd=0, highlightthickness=0,
                           wrap="char", font=theme.font(11), spacing2=3)
            body.insert("1.0", item[2 + side])
            body.configure(state="disabled")
            theme.grid_tree(body, content)

    render()
    return win
