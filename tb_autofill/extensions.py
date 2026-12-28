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
    from tkinter import Toplevel, Listbox, ttk, filedialog, simpledialog, Text
    from pathlib import Path
    from . import dialogs, permissions
    db = Extensions(app.store.path.with_name("extensions.sqlite3"))
    win = Toplevel(app)
    win.title("办公技能与 MCP")
    ttk.Label(win, text="在「办公」对话中调用。导入只读取 SKILL.md，不安装附带依赖。").pack()
    listing = Listbox(win, width=70, height=6)
    listing.pack(fill="x")
    editor = Text(win, width=72, height=15)
    editor.pack(fill="both", expand=True)
    entries = []
    def refresh():
        entries[:] = db.sql("SELECT name,source,content,enabled FROM installed")
        listing.delete(0, "end")
        for name,source,_,enabled in entries:
            listing.insert("end", f"{'启用' if enabled else '停用'} · {name} · {source}")
    def show(event):
        if listing.curselection():
            editor.delete("1.0", "end")
            editor.insert("end", entries[listing.curselection()[0]][2])
    listing.bind("<<ListboxSelect>>", show)
    def change(task):
        if app.busy or app.agent_running or permissions.policy(app).mode == "只读":
            return dialogs.showinfo("暂不可用", "请结束当前任务并切换到标准或高度自主模式。", parent=win)
        try:
            if task in ("停用/启用", "卸载", "撤销授权"):
                if not listing.curselection():
                    return
                name = entries[listing.curselection()[0]][0]
                sql = {"卸载":"DELETE FROM installed WHERE name=?",
                       "停用/启用":"UPDATE installed SET enabled=1-enabled WHERE name=?",
                       "撤销授权":"UPDATE installed SET grant_digest='' WHERE name=?"}
                if dialogs.askyesno(task, name, parent=win):
                    db.sql(sql[task], (name,))
            elif task == "MCP":
                name = simpledialog.askstring(task, "服务名称", parent=win)
                url = simpledialog.askstring(task, "Streamable HTTP 服务地址，不含密钥", parent=win)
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
                    source = simpledialog.askstring(task, "粘贴固定提交版本的 SKILL.md 链接，确认后从 GitHub 下载。", parent=win)
                    if not source:
                        return
                    body = github(source)
                else:
                    body = editor.get("1.0","end").strip()
                if dialogs.askyesno("安装或更新同名技能", source+"\n"+body[:400], parent=win):
                    db.install(source, body)
            refresh()
        except Exception as exc:
            dialogs.showerror("未完成", str(exc), parent=win)
    bar = ttk.Frame(win)
    bar.pack()
    for name in ("本地导入","GitHub","保存编辑","MCP","停用/启用","撤销授权","卸载"):
        ttk.Button(bar, text=name, command=lambda task=name: change(task)).pack(side="left")
    editor.insert("end","---\nname: 我的技能\n---\n在这里写操作说明。")
    refresh()
