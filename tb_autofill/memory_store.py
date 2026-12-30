"""本地对话归档。范围先于检索，原文不参与不同项目的搜索。"""
import hashlib
import re
import sqlite3
from contextlib import closing
from uuid import uuid4

from . import memory_sources
from .agent import clean_chat_text
from .memory_sources import DIGEST_PREFIX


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
                CREATE TABLE IF NOT EXISTS threads(
                    scope TEXT, thread TEXT, title TEXT DEFAULT '', pinned INTEGER DEFAULT 0,
                    PRIMARY KEY(scope, thread));
                CREATE TABLE IF NOT EXISTS memories(
                    id INTEGER PRIMARY KEY, scope TEXT, thread TEXT, turn_id INTEGER,
                    source TEXT, content TEXT, superseded INTEGER DEFAULT 0);
                CREATE INDEX IF NOT EXISTS memory_scope ON memories(scope, thread, id);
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

    def _exists(self, scope, thread):
        return bool(self.sql("SELECT 1 FROM turns WHERE scope=? AND thread=? LIMIT 1", (scope, thread)))

    def rename(self, scope, thread, title):
        if not self._exists(scope, thread):
            return False
        title = str(title or "").strip()[:60]
        self.sql("INSERT INTO threads(scope,thread,title) VALUES(?,?,?) "
                 "ON CONFLICT(scope,thread) DO UPDATE SET title=excluded.title", (scope, thread, title))
        return True

    def pin(self, scope, thread, pinned=True):
        if not self._exists(scope, thread):
            return False
        self.sql("INSERT INTO threads(scope,thread,pinned) VALUES(?,?,?) "
                 "ON CONFLICT(scope,thread) DO UPDATE SET pinned=excluded.pinned",
                 (scope, thread, 1 if pinned else 0))
        return True

    def _auto_title(self, scope, thread):
        questions = [q for (q,) in self.sql(
            "SELECT question FROM turns WHERE scope=? AND thread=? ORDER BY id", (scope, thread))]
        if not questions:
            return "新对话"
        title = " ".join(questions[0].split())
        if title in {"你好", "你好。", "嗨", "hi", "您好", "啊", "嗯", "哦", "在吗", "hello"} and len(questions) > 1:
            title = " ".join(questions[1].split())
        if len(title) <= 1:
            title = "新对话"
        return re.split("[。！？\\n]", title, maxsplit=1)[0] or title

    def threads(self, scope, query=""):
        word = str(query or "").strip()
        rows = self.sql("SELECT thread, max(id) FROM turns WHERE scope=? GROUP BY thread", (scope,))
        meta = {thread: (title or "", pinned) for thread, title, pinned in
                self.sql("SELECT thread,title,pinned FROM threads WHERE scope=?", (scope,))}
        found = []
        for thread, last in rows:
            custom, pinned = meta.get(thread, ("", 0))
            if word and word not in custom and not self.sql(
                    "SELECT 1 FROM turns WHERE scope=? AND thread=? AND (instr(question,?) OR instr(reply,?)) LIMIT 1",
                    (scope, thread, word, word)):
                continue
            found.append((not bool(pinned), -last, thread, custom.strip() or self._auto_title(scope, thread),
                          bool(pinned)))
        found.sort()
        return [{"thread": thread, "title": title, "pinned": pinned}
                for _, _, thread, title, pinned in found]

    def destination(self, scope, thread):
        rows = self.sql("SELECT url FROM destinations WHERE scope=? AND thread=?", (scope, thread))
        return rows[0][0] if rows else ""

    def save(self, scope, thread, question, reply, destination="", observations=()):
        if destination:
            self.sql("INSERT OR REPLACE INTO destinations VALUES(?,?,?)", (scope, thread, destination))
        with closing(sqlite3.connect(self.path)) as db, db:
            cursor = db.execute("INSERT INTO turns(scope,thread,question,reply) VALUES(?,?,?,?)",
                                (scope, thread, question, reply))
            turn_id = cursor.lastrowid
            inserted = []
            for item in memory_sources.extract(question, reply, observations):
                record = db.execute(
                    "INSERT INTO memories(scope,thread,turn_id,source,content) VALUES(?,?,?,?,?)",
                    (scope, thread, turn_id, item["source"], item["content"]))
                inserted.append(dict(item, id=record.lastrowid))
            corrections = [item for item in inserted if item["source"] == "user_correction"]
            if corrections:
                prior = db.execute(
                    "SELECT id, content FROM memories WHERE scope=? AND thread=? AND "
                    "source='assistant_speculation' AND superseded=0 AND id<? ORDER BY id DESC LIMIT 20",
                    (scope, thread, corrections[0]["id"])).fetchall()
                for index, (item_id, content) in enumerate(prior):
                    if index < 6 or any(memory_sources.overlaps(content, item["content"])
                                        for item in corrections):
                        db.execute("UPDATE memories SET superseded=1 WHERE id=?", (item_id,))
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

    def memories(self, scope, thread, query=""):
        """按来源列出的记忆条目；superseded 表示已被用户更正的旧推测。"""
        rows = self.sql("SELECT id, turn_id, source, content, superseded FROM memories "
                        "WHERE scope=? AND thread=? ORDER BY id", (scope, thread))
        items = [{"id": item_id, "turn_id": turn_id, "source": source, "content": content,
                  "superseded": bool(superseded)}
                 for item_id, turn_id, source, content, superseded in rows]
        word = str(query or "").strip()
        if word:
            items = [item for item in items if word in item["content"]]
        return items

    def _legacy_context(self, turns, text, limit):
        if sum(len(q)+len(a) for q,a in turns) > limit:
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

    def context(self, scope, thread, text, limit=12000):
        """返回可发送的历史；带来源标注的摘要与原文并存，压缩时保留来源和限定条件。"""
        turns = self.search(scope, thread)
        items = self.memories(scope, thread) if turns else []
        total = sum(len(q) + len(a) for q, a in turns)
        if not items:
            return self._legacy_context(turns, text, limit)
        significant = any(item["source"] in {"assistant_speculation", "user_correction",
                                             "tool_observation"} for item in items)
        if total <= limit and not significant:
            return self._legacy_context(turns, text, limit)
        digest_limit = (min(limit, 4000) if total <= limit
                        else min(limit, max(280, int(limit * 0.65))))
        digest = memory_sources.build_digest(items, text, digest_limit)
        remaining = limit - len(digest)
        raw = self._legacy_context(turns, text, remaining) if remaining > 120 else []
        if digest:
            return [{"role": "user", "content": digest}, *raw]
        return raw if raw else self._legacy_context(turns, text, limit)


def pairs(history):
    """从带摘要的历史消息中取出原始问答对，摘要与偏好提示不计入轮次。"""
    raw = [item for item in history
           if not (item.get("role") == "user" and str(item.get("content") or "").startswith(
               (DIGEST_PREFIX, "以下仅为表达偏好", "【分层记忆")))]
    return [(first.get("content", ""), second.get("content", ""))
            for first, second in zip(raw[::2], raw[1::2])
            if first.get("role") == "user" and second.get("role") == "assistant"]


def current(app):
    key = scope(app)
    store = Archive(app.store.path.with_name("conversation.sqlite3"))
    if getattr(app, "memory_scope", None) != key:
        app.memory_scope = key
        app.memory_thread = store.latest(key)
    return store, key, app.memory_thread


def manage(app):
    import tkinter as tk
    from tkinter import ttk
    from . import theme, dialogs
    db, key, thread = current(app)
    win = tk.Toplevel(app, bg=theme.PAPER)
    win.title("记忆与原文")
    win.transient(app)
    theme.fit_window(win, 710, 610, min_width=550, min_height=490)
    win.bind("<Escape>", lambda _: win.destroy())
    frame = tk.Frame(win, bg=theme.PAPER)
    frame.pack(fill="both", expand=True, padx=theme.px(win, 24), pady=theme.px(win, 18))
    header = tk.Frame(frame, bg=theme.PAPER)
    header.pack(fill="x")
    tk.Label(header, text="回复偏好", font=theme.font(16, family="display"),
             bg=theme.PAPER, fg=theme.INK).pack(side="left")
    scope_label = "当前项目" if key != "general" else "通用对话"
    tk.Label(header, text=scope_label, font=theme.font(10),
             bg=theme.PAPER, fg=theme.MUTED).pack(side="right")
    tk.Label(frame, text="只记录表达习惯。请勿填写凭据或客户数据。", font=theme.font(10),
             bg=theme.PAPER, fg=theme.MUTED).pack(anchor="w", pady=(4, 10))
    card = theme.RoundCard(frame, pad=theme.px(win, 12))
    card.pack(fill="x")
    listing = tk.Frame(card.body, bg=theme.SURFACE)
    listing.pack(fill="x")
    box = tk.Listbox(listing, height=4, font=theme.font(11), activestyle="none",
                     bg=theme.SURFACE, fg=theme.INK, bd=0, highlightthickness=0,
                     selectbackground=theme.PAPER_DEEP, selectforeground=theme.INK, exportselection=False)
    theme.grid_tree(box, listing, horizontal=True)
    bar = tk.Frame(card.body, bg=theme.SURFACE)
    bar.pack(fill="x", pady=(8, 0))
    entry = ttk.Entry(bar, font=theme.font(10))
    entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
    items = []

    def refresh():
        items[:] = db.preferences(key)
        box.delete(0, "end")
        entry.delete(0, "end")
        for _, value in items:
            box.insert("end", value)
        box.configure(height=min(4, max(1, len(items))))
        if not items:
            box.insert("end", "还没有偏好，可以在下方添加。")
            box.itemconfigure(0, fg=theme.MUTED)

    def select(_):
        if items and box.curselection():
            entry.delete(0, "end")
            entry.insert(0, items[box.curselection()[0]][1])

    def change(action):
        selected = box.curselection()
        if action and not (selected and items):
            return dialogs.showinfo("请选择偏好", "请先选择要修改或删除的偏好。", parent=win)
        item = items[selected[0]][0] if action else None
        value = entry.get().strip()
        if action == 2:
            if not dialogs.askyesno("删除偏好", items[selected[0]][1], parent=win):
                return
            value = ""
        elif not clean_chat_text(value).strip():
            entry.focus_set()
            return
        db.preference(key, value, item)
        refresh()

    box.bind("<<ListboxSelect>>", select)
    for i, title in enumerate(("添加", "修改", "删除")):
        theme.Action(bar, title, lambda n=i: change(n), quiet=i == 2, primary=i == 0).pack(side="left", padx=2)
    refresh()

    search = tk.Frame(frame, bg=theme.PAPER)
    search.pack(fill="x", pady=(18, 10))
    tk.Label(search, text="对话原文", font=theme.font(14, family="display"),
             bg=theme.PAPER, fg=theme.INK).pack(side="left")
    archive = theme.RoundCard(frame, pad=theme.px(win, 12))
    archive.pack(fill="both", expand=True)
    output = tk.Text(archive.body, width=1, height=1, wrap="char", font=theme.font(11), spacing2=3,
                     bg=theme.SURFACE, fg=theme.INK, bd=0, highlightthickness=0)
    output.tag_configure("speaker", foreground=theme.MUTED, font=theme.font(10), spacing3=5)
    theme.grid_tree(output, archive.body)

    def find(_=None):
        output.configure(state="normal")
        output.delete("1.0", "end")
        matches = db.search(key, thread, word.get())
        if not matches:
            output.insert("end", "没有匹配的内容" if word.get() else "当前对话暂无记录", "speaker")
        for q, a in matches:
            output.insert("end", "你\n", "speaker", q+"\n\n", (), "助手\n", "speaker", a+"\n\n", ())
        output.configure(state="disabled")

    theme.Action(search, "搜索", find).pack(side="right")
    word = ttk.Entry(search, font=theme.font(10))
    word.pack(side="right", padx=(6, 8))
    word.bind("<Return>", find)
    find()
