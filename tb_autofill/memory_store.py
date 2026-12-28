"""本地对话归档。范围先于检索，原文不参与不同项目的搜索。"""
import hashlib
import re
import sqlite3
from contextlib import closing
from uuid import uuid4

from .agent import clean_chat_text


def scope(app):
    if not app.loaded_subject:
        return "general"
    from .models import ledger_digest
    from pathlib import Path
    from .fields import file_digest
    template = app.template_var.get()
    version = file_digest(Path(template)) if template and Path(template).is_file() else ""
    data = (app.loaded_subject, ledger_digest(app.rows or []), app.period_var.get(), template, version)
    return hashlib.sha256(repr(data).encode()).hexdigest()


class Archive:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(exist_ok=True, parents=True)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS turns(
                    id INTEGER PRIMARY KEY, scope TEXT, thread TEXT, question TEXT, reply TEXT);
                CREATE INDEX IF NOT EXISTS chats ON turns(scope, thread, id);
                CREATE TABLE IF NOT EXISTS destinations(
                    scope TEXT, thread TEXT, url TEXT, PRIMARY KEY(scope, thread));
                CREATE TABLE IF NOT EXISTS prefs(
                    id INTEGER PRIMARY KEY, scope TEXT, value TEXT, UNIQUE(scope, value));
            """)

    def sql(self, query, params=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, params).fetchall()

    def recent(self, scope):
        return self.sql("""SELECT t.thread, t.question FROM turns t JOIN
                           (SELECT thread, min(id) first, max(id) last FROM turns
                            WHERE scope=? GROUP BY thread ORDER BY last DESC LIMIT 12) s
                           ON t.id=s.first ORDER BY s.last DESC""", (scope,))

    def latest(self, scope):
        rows = self.sql("SELECT thread FROM turns WHERE scope=? ORDER BY id DESC LIMIT 1", (scope,))
        return rows[0][0] if rows else uuid4().hex

    def destination(self, scope, thread):
        rows = self.sql("SELECT url FROM destinations WHERE scope=? AND thread=?", (scope, thread))
        return rows[0][0] if rows else ""

    def save(self, scope, thread, question, reply, destination=""):
        if destination:
            self.sql("INSERT OR REPLACE INTO destinations VALUES(?,?,?)", (scope, thread, destination))
        self.sql("INSERT INTO turns(scope,thread,question,reply) VALUES(?,?,?,?)",
                 (scope, thread, question, reply))
        for matched in re.finditer(r"(?:以后|今后|下次|记住[，：: ]*)([^。！？\n]{2,100})", question):
            value = matched[1]
            if re.fullmatch(r"(?:请|回答|回复|说话|给我|尽量|都|用|写|时|要|再|点|一些|一点|"
                            r"简短|简洁|通俗|直接|中文|英文|详细|先说结论|少用列表|不要列点|自然|，| )+", value):
                self.preference(scope, value)

    def preference(self, scope, value, item=None):
        value = clean_chat_text(value)[:300]
        if item is None and value:
            self.sql("INSERT OR IGNORE INTO prefs(scope,value) VALUES(?,?)", (scope, value))
        elif value:
            self.sql("UPDATE OR IGNORE prefs SET value=? WHERE scope=? AND id=?", (value, scope, item))
        else:
            self.sql("DELETE FROM prefs WHERE scope=? AND id=?", (scope, item))

    def preferences(self, scope):
        return self.sql("SELECT id,value FROM prefs WHERE scope=? ORDER BY id", (scope,))

    def search(self, scope, thread, word=""):
        return self.sql("SELECT question,reply FROM turns WHERE scope=? AND thread=? "
                        "AND (instr(question,?) OR instr(reply,?)) ORDER BY id", (scope, thread, word, word))

    def context(self, scope, thread, text, limit=12000):
        turns = self.search(scope, thread)
        if sum(len(q)+len(a) for q,a in turns) > limit:
            # 抽取式压缩，优先保留近期原文、更正与命中问题的旧片段。
            terms = set(re.findall(r"[a-zA-Z0-9]{3,}|[\u4e00-\u9fff]{2}", text))
            def rank(pair):
                i, (q, a) = pair
                return (i >= len(turns)-3, bool(re.search("更正|改成|改为|只取|取消", q)),
                        sum(t in q+a for t in terms), i)
            selected = []
            left = limit
            for i,(q,a) in sorted(enumerate(turns), key=rank, reverse=True):
                size = min(left//2, 1500 if i >= len(turns)-3 else 180)
                if size < 20:
                    break
                q,a = q[:size], a[:size]
                selected.append((i,q,a))
                left -= len(q)+len(a)
            turns = [(q,a) for i,q,a in sorted(selected)]
        return [{"role": role, "content": value} for q,a in turns
                for role,value in (("user", q), ("assistant", a))]


def current(app):
    key = scope(app)
    store = Archive(app.store.path.with_name("conversation.sqlite3"))
    if getattr(app, "memory_scope", None) != key:
        app.memory_scope = key
        app.memory_thread = store.latest(key)
    return store, key, app.memory_thread


def manage(app):
    import tkinter as tk
    from tkinter import ttk, simpledialog
    db, key, thread = current(app)
    win = tk.Toplevel(app)
    win.title("记忆与原文 · 当前范围")
    box = tk.Listbox(win, width=64, height=6)
    box.pack(fill="x")
    items = []

    def refresh():
        items[:] = db.preferences(key)
        box.delete(0, "end")
        for _, value in items:
            box.insert("end", value)

    def change(action):
        selected = box.curselection()
        if action and not selected:
            return
        item, old = items[selected[0]] if action else (None, "")
        value = "" if action == 2 else simpledialog.askstring("回复偏好", "仅记录表达习惯，不要填写凭据或客户数据。",
                                                           initialvalue=old, parent=win)
        if value is not None:
            db.preference(key, value, item)
            refresh()
    refresh()
    bar = ttk.Frame(win)
    bar.pack(fill="x")
    for i,label in enumerate(("添加偏好", "修改", "删除")):
        ttk.Button(bar, text=label, command=lambda n=i: change(n)).pack(side="left")
    word = ttk.Entry(win)
    word.pack(fill="x")
    output = tk.Text(win, width=64, height=15, wrap="char")
    def find():
        output.delete("1.0", "end")
        for q,a in db.search(key, thread, word.get()):
            output.insert("end", f"我　{q}\n助手　{a}\n\n")
    ttk.Button(win, text="检索当前对话原文", command=find).pack()
    output.pack(fill="both", expand=True)
    find()
