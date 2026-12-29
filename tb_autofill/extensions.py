"""本地安装说明型技能。只运行无宿主导入的 WebAssembly，不执行仓库安装脚本。"""
import asyncio
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit
from urllib.request import build_opener

from .ai import _NoRedirect


def github(url):
    match = re.fullmatch(r"https://github.com/([\w.-]+/[\w.-]+)/blob/([a-fA-F0-9]{40})/([\w./-]*SKILL\.md)", url)
    if not match or ".." in url:
        raise ValueError("请使用 GitHub 固定 40 位提交号的 SKILL.md 文件链接。")
    repo, version, path = match.groups()
    with build_opener(_NoRedirect()).open(
            f"https://raw.githubusercontent.com/{repo}/{version}/{path}", timeout=12) as response:
        return response.read(65537).decode("utf-8-sig")


def compute(code, values):
    import subprocess
    import sys
    from pathlib import Path
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        raise PermissionError("当前发行环境没有受限计算工作进程。")
    if not isinstance(values, list) or len(code) > 16384 or len(values) > 32:
        raise ValueError("计算输入超限。")
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-c",
         "import sys,json;sys.path.insert(0,sys.argv[1]);"
         "from tb_autofill.extensions import _compute;print(_compute(*json.load(sys.stdin)))",
         str(Path(__file__).resolve().parents[1])],
        input=json.dumps([code, values]), text=True, capture_output=True, timeout=8,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if process.returncode:
        raise ValueError("计算未完成，请检查整数模块、资源限制与 wasmtime 环境。")
    return process.stdout.strip()


def _compute(code, values):
    import wasmtime as w
    if len(code) > 16384 or len(values) > 32 or not all(type(v) is int for v in values):
        raise ValueError("仅支持小型整数计算模块。")
    config = w.Config()
    config.consume_fuel = True
    engine = w.Engine(config)
    store = w.Store(engine)
    store.set_limits(memory_size=1048576, table_elements=256, instances=1, tables=1, memories=1)
    store.set_fuel(100000)
    module = w.Module(engine, code)
    if module.imports:
        raise PermissionError("不能导入文件、网络或宿主函数。")
    run = w.Instance(store, module, []).exports(store)["run"]
    return str(run(store, *values))


def endpoint(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in {"127.0.0.1","::1"})):
        raise ValueError("MCP 仅支持 HTTPS 或本机回环 HTTP。")
    if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or "\\" in url:
        raise ValueError("请填写不含凭据的 MCP 地址。")
    return url


async def mcp_request(url, name, args):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    import httpx
    async with asyncio.timeout(25), httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
        async with streamable_http_client(endpoint(url), http_client=client) as (reader, writer, _):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                if not name:
                    return str((await session.list_tools()).tools)[:5000]
                result = await session.call_tool(name, args)
                return str(result.content)[:5000]


class Extensions:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.sql("""CREATE TABLE IF NOT EXISTS installed(
            name TEXT PRIMARY KEY, source TEXT, content TEXT, enabled INTEGER, grant_digest TEXT)""")

    def sql(self, query, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, params).fetchall()

    def install(self, source, content):
        if not content.strip() or len(content) > 65536:
            raise ValueError("说明不能为空或超过 64K。")
        name = re.search(r"(?m)^name:\s*([a-zA-Z0-9_\-\u4e00-\u9fff]{1,48})\s*$", content)
        if not name:
            raise ValueError("请提供 name: 技能名。")
        self.sql("INSERT OR REPLACE INTO installed VALUES(?,?,?,1,'')", (name[1], source, content))

    def register(self, name, url):
        if not re.fullmatch(r"[\w-]{1,40}", name):
            raise ValueError("名称仅限文字、数字、横线和下划线。")
        self.sql("INSERT OR REPLACE INTO installed VALUES(?,?,?,1,'')", (name, endpoint(url), "",))

    @property
    def actions(self):
        return {("skill_" if body else "mcp_")+name:
                ("读取技能说明，data 可传整数数组运行 wat 代码块" if body else "name 留空列出工具，调用时传工具名和 JSON 参数 data")
                for name,body in self.sql("SELECT name,content FROM installed WHERE enabled=1")}

    def call(self, action, name, data, confirm, policy):
        kind, _, key = action.partition("_")
        rows = self.sql("SELECT source,content,grant_digest FROM installed WHERE name=? AND enabled=1", (key,))
        if not rows:
            raise PermissionError
        source, body, grant = rows[0]
        if kind == "mcp" and not body:
            if name and policy.mode == "只读":
                raise PermissionError
            if not policy.allow("remote", f"MCP {source}\n{name or '列出工具'}\n{data}", confirm):
                raise PermissionError
            return asyncio.run(mcp_request(source, name, json.loads(data or "{}")))
        if kind != "skill" or not body:
            raise PermissionError
        if not data:
            return body[:6000]
        code = re.search(r"~~~wat\n(.*?)\n~~~", body, re.S)
        if not code:
            raise ValueError("未找到受支持的计算模块。")
        digest = hashlib.sha256((source+"\n"+body).encode()).hexdigest()
        if not policy.allow("trusted_script" if digest == grant else "script",
                            f"{key} · {source}\n版本 {digest}\n仅整数计算，无文件与网络权限\n{code[1]}", confirm):
            raise PermissionError
        value = compute(code[1], json.loads(data))
        self.sql("UPDATE installed SET grant_digest=? WHERE name=? AND content=? AND source=?",
                 (digest, key, body, source))
        return value


def manage(app):
    import tkinter as tk
    from tkinter import ttk, filedialog
    from pathlib import Path
    from . import dialogs, permissions, theme
    db = Extensions(app.store.path.with_name("extensions.sqlite3"))
    win = tk.Toplevel(app, bg=theme.PAPER)
    win.title("技能与 MCP")
    win.transient(app)
    theme.fit_window(win, 795, 605, min_width=625, min_height=500)
    frame = tk.Frame(win, bg=theme.PAPER)
    frame.pack(fill="both", expand=True, padx=theme.px(win, 24), pady=theme.px(win, 18))
    bar = tk.Frame(frame, bg=theme.PAPER)
    bar.pack(fill="x")
    tk.Label(bar, text="技能与 MCP", font=theme.font(16, family="display"),
             fg=theme.INK, bg=theme.PAPER).pack(side="left")
    tk.Label(frame, text="办公对话可使用已启用的技能。导入仅读取 SKILL.md，不安装附带依赖。",
             font=theme.font(10), bg=theme.PAPER, fg=theme.MUTED).pack(anchor="w", pady=(5, 12))
    catalog = theme.RoundCard(frame, pad=theme.px(win, 12))
    catalog.pack(fill="x")
    items = tk.Frame(catalog.body, bg=theme.SURFACE)
    items.pack(fill="x")
    listing = tk.Listbox(items, height=5, bg=theme.SURFACE, fg=theme.INK, activestyle="none",
                         bd=0, highlightthickness=0, font=theme.font(10), exportselection=False,
                         selectbackground=theme.PAPER_DEEP, selectforeground=theme.INK)
    theme.grid_tree(listing, items, horizontal=True)
    actions = tk.Frame(catalog.body, bg=theme.SURFACE)
    heading = tk.Frame(frame, bg=theme.PAPER)
    heading.pack(fill="x", pady=(14, 8))
    tk.Label(heading, text="技能说明", font=theme.font(14, family="display"),
             fg=theme.INK, bg=theme.PAPER).pack(side="left")
    card = theme.RoundCard(frame, pad=theme.px(win, 12))
    card.pack(fill="both", expand=True)
    editor = tk.Text(card.body, width=1, height=1, bd=0, highlightthickness=0, wrap="char",
                     bg=theme.SURFACE, fg=theme.INK, font=theme.font(11), spacing2=4, undo=True)
    theme.grid_tree(editor, card.body)

    def prompt(task):
        modal = tk.Toplevel(win, bg=theme.PAPER)
        modal.title(task)
        modal.transient(win)
        theme.fit_window(modal, 520, 265 if task == "MCP" else 205, min_width=470, min_height=200)
        body = tk.Frame(modal, bg=theme.PAPER)
        body.pack(fill="both", expand=True, padx=22, pady=18)
        fields = []
        labels = (("服务名称", "Streamable HTTP 服务地址，不含密钥") if task == "MCP" else
                  ("固定提交版本的 SKILL.md 链接，确认后从 GitHub 下载",))
        for title in labels:
            tk.Label(body, text=title, font=theme.font(10), fg=theme.INK, bg=theme.PAPER).pack(anchor="w")
            field = ttk.Entry(body, font=theme.font(10))
            field.pack(fill="x", pady=(4, 10))
            fields.append(field)
        result = []
        def submit(_=None):
            for entry in fields:
                if not entry.get().strip():
                    entry.focus_set()
                    return
            result.extend(entry.get().strip() for entry in fields)
            modal.destroy()
        theme.Action(body, "继续" if task == "MCP" else "下载", submit, primary=True).pack(side="right")
        theme.Action(body, "取消", modal.destroy, quiet=True).pack(side="right")
        modal.bind("<Escape>", lambda _: modal.destroy())
        modal.bind("<Return>", submit)
        fields[0].focus_set()
        modal.grab_set()
        win.wait_window(modal)
        return result

    entries = []
    def refresh():
        entries[:] = db.sql("SELECT name,source,content,enabled FROM installed")
        listing.delete(0, "end")
        listing.configure(height=min(5, max(1, len(entries))))
        if entries:
            actions.pack(fill="x", pady=(8, 0))
        else:
            actions.pack_forget()
            listing.insert("end", "还没有技能。可以导入文件，也可以在下方编写。")
            listing.itemconfigure(0, fg=theme.MUTED)
        for name,source,_,enabled in entries:
            listing.insert("end", f"{'启用' if enabled else '停用'} · {name} · {source}")
    def show(event):
        if entries and listing.curselection():
            editor.delete("1.0", "end")
            editor.insert("end", entries[listing.curselection()[0]][2])
    listing.bind("<<ListboxSelect>>", show)
    def change(task):
        if app.busy or app.agent_running or permissions.policy(app).mode == "只读":
            return dialogs.showinfo("暂不可用", "请结束当前任务并切换到标准或高度自主模式。", parent=win)
        try:
            if task in ("停用/启用", "卸载", "撤销授权"):
                if not entries or not listing.curselection():
                    return dialogs.showinfo("请选择技能", "请先选择要管理的技能或服务。", parent=win)
                name = entries[listing.curselection()[0]][0]
                sql = {"卸载":"DELETE FROM installed WHERE name=?",
                       "停用/启用":"UPDATE installed SET enabled=1-enabled WHERE name=?",
                       "撤销授权":"UPDATE installed SET grant_digest='' WHERE name=?"}
                if dialogs.askyesno(task, name, parent=win):
                    db.sql(sql[task], (name,))
            elif task == "MCP":
                values = prompt(task)
                if not values:
                    return
                name, url = values
                if name and url and dialogs.askyesno(task, f"注册或替换 {name}\n{url}", parent=win):
                    db.register(name, url)
            else:
                source = "本地编辑"
                if task == "本地导入":
                    source = filedialog.askopenfilename(parent=win, filetypes=[("技能", "SKILL.md")])
                    if not source:
                        return
                    with Path(source).open(encoding="utf-8-sig") as handle:
                        body = handle.read(65537)
                elif task == "GitHub":
                    values = prompt(task)
                    if not values:
                        return
                    source = values[0]
                    body = github(source)
                else:
                    body = editor.get("1.0","end").strip()
                if dialogs.askyesno("安装或更新同名技能", source+"\n"+body[:400], parent=win):
                    db.install(source, body)
            refresh()
        except Exception as exc:
            dialogs.showerror("未完成", str(exc), parent=win)
    for title, task in (("添加 MCP", "MCP"), ("从 GitHub 导入", "GitHub"), ("本地导入", "本地导入")):
        theme.Action(bar, title, lambda t=task: change(t)).pack(side="right", padx=3)
    for task in ("停用/启用", "撤销授权", "卸载"):
        theme.Action(actions, task, lambda t=task: change(t), quiet=True).pack(side="left", padx=2)
    theme.Action(heading, "保存编辑", lambda: change("保存编辑"), primary=True).pack(side="right")
    editor.insert("end","---\nname: 我的技能\n---\n在这里写操作说明。")
    refresh()
