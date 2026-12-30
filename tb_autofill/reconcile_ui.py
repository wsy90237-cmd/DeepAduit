"""两表对账本地界面：选表/列、十进制对账、差异追溯与导出（不联网、不改源文件）。"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, ttk

from . import reconcile, sheets, theme

SIDES = (("left", "左表"), ("right", "右表"))


def _digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


class ReconcileDialog(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app, bg=theme.PAPER)
        self.app = app
        self.title("两表对账")
        self.transient(app)
        self.state = {side: {"path": None, "digest": "", "info": None, "sheet": "",
                             "header_row": 1, "columns": [], "duplicates": []}
                      for side, _ in SIDES}
        self.result = None
        self.entries = []
        self.exported = None
        self._build()
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.bind("<Escape>", lambda _event: self.destroy())
        theme.fit_window(self, 1000, 760, min_width=780, min_height=560)

    def _label(self, parent, text="", *, fg=theme.MUTED, size=9, bg=theme.PAPER, weight="normal", **options):
        return tk.Label(parent, text=text, bg=bg, fg=fg, font=theme.font(size, weight=weight), anchor="w",
                        justify="left", **options)

    def _build(self):
        outer = tk.Frame(self, bg=theme.PAPER)
        outer.pack(fill="both", expand=True, padx=18, pady=14)
        outer.columnconfigure(0, weight=1)
        outer.columnconfigure(1, weight=1)
        self._label(outer, "两表对账", fg=theme.INK, size=13, weight="bold").grid(
            row=0, column=0, sticky="w")
        self._label(outer, "只在本机读取你选中的两个文件，不上传、不修改源文件；差异仅按分类列示，不判断为错账。",
                    bg=theme.PAPER).grid(row=0, column=1, sticky="e")
        self.panels = {}
        for col, (side, title) in enumerate(SIDES):
            self.panels[side] = self._side_panel(outer, side, title)
            self.panels[side].grid(row=1, column=col, sticky="nsew", padx=(0, 8) if col == 0 else (8, 0),
                                   pady=(10, 8))
        bar = tk.Frame(outer, bg=theme.PAPER)
        bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        theme.Action(bar, "开始对账", self.run_reconcile, primary=True).pack(side="left")
        self.export_btn = theme.Action(bar, "导出明细与汇总", self._choose_export)
        self.export_btn.set_enabled(False)
        self.export_btn.pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="关闭", style="Quiet.TButton", command=self.destroy).pack(side="right")
        self.status = self._label(outer, "", fg=theme.MUTED)
        self.status.grid(row=3, column=0, columnspan=2, sticky="ew")
        self.summary = self._label(outer, "尚未对账", fg=theme.INK, size=10, bg=theme.PAPER)
        self.summary.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(4, 6))

        body = tk.Frame(outer, bg=theme.PAPER)
        body.grid(row=5, column=0, columnspan=2, sticky="nsew")
        outer.rowconfigure(5, weight=1)
        body.columnconfigure(0, weight=3)
        body.columnconfigure(1, weight=2)
        body.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(body, columns=("category", "key", "left", "right", "diff", "note"),
                                 show="headings", selectmode="browse")
        for key, text, width in (("category", "分类", 74), ("key", "键", 90), ("left", "左行号/金额", 110),
                                 ("right", "右行号/金额", 110), ("diff", "差额", 80), ("note", "说明", 120)):
            self.tree.heading(key, text=text, anchor="w")
            self.tree.column(key, width=theme.px(self, width), anchor="w", stretch=key == "note")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        right = tk.Frame(body, bg=theme.SURFACE, highlightbackground=theme.HAIRLINE, highlightthickness=1)
        right.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        self._label(right, "差异来源与计算依据", fg=theme.INK, size=10, bg=theme.SURFACE).pack(
            anchor="w", padx=10, pady=(8, 4))
        self.detail = self._label(right, "点击左侧一条记录查看双方来源行与计算依据。", fg=theme.MUTED,
                                  bg=theme.SURFACE, wraplength=theme.px(self, 260))
        self.detail.pack(fill="x", padx=10, pady=(0, 8))

    def _side_panel(self, parent, side, title):
        card = tk.Frame(parent, bg=theme.SURFACE, highlightbackground=theme.HAIRLINE, highlightthickness=1)
        card.columnconfigure(0, weight=1)
        self._label(card, title, fg=theme.INK, size=11, weight="bold", bg=theme.SURFACE).grid(
            row=0, column=0, sticky="w", padx=10, pady=(8, 2))
        path_row = tk.Frame(card, bg=theme.SURFACE)
        path_row.grid(row=1, column=0, sticky="ew", padx=10, pady=(0, 4))
        path_row.columnconfigure(0, weight=1)
        var = tk.StringVar(master=self, value="尚未选择文件")
        self.state[side]["path_var"] = var
        self._label(path_row, textvariable=var, fg=theme.INK, bg=theme.SURFACE).grid(row=0, column=0, sticky="ew")
        ttk.Button(path_row, text="选择文件…", style="CardQuiet.TButton",
                   command=lambda: self.pick(side)).grid(row=0, column=1, sticky="e")
        sheet_row = tk.Frame(card, bg=theme.SURFACE)
        sheet_row.grid(row=2, column=0, sticky="ew", padx=10, pady=2)
        self._label(sheet_row, "工作表", bg=theme.SURFACE, size=9).pack(side="left")
        sheet_box = ttk.Combobox(sheet_row, state="readonly", width=24, font=theme.font(10))
        sheet_box.pack(side="left", padx=(6, 0), fill="x", expand=True)
        sheet_box.bind("<<ComboboxSelected>>", lambda _e: self._sheet_changed(side))
        self.state[side]["sheet_box"] = sheet_box
        info = self._label(card, "", fg=theme.MUTED, bg=theme.SURFACE, wraplength=theme.px(self, 380))
        info.grid(row=3, column=0, sticky="ew", padx=10)
        self.state[side]["sheet_info"] = info
        head_row = tk.Frame(card, bg=theme.SURFACE)
        head_row.grid(row=4, column=0, sticky="ew", padx=10, pady=2)
        self._label(head_row, "表头行", bg=theme.SURFACE, size=9).pack(side="left")
        head_box = ttk.Combobox(head_row, state="readonly", width=10, font=theme.font(10))
        head_box.pack(side="left", padx=(6, 0))
        head_box.bind("<<ComboboxSelected>>", lambda _e: self._header_changed(side))
        self.state[side]["head_box"] = head_box
        preview = self._label(card, "", fg=theme.MUTED, bg=theme.SURFACE, wraplength=theme.px(self, 420))
        preview.grid(row=5, column=0, sticky="ew", padx=10, pady=(2, 4))
        self.state[side]["preview"] = preview
        cols_row = tk.Frame(card, bg=theme.SURFACE)
        cols_row.grid(row=6, column=0, sticky="ew", padx=10, pady=(2, 8))
        self._label(cols_row, "业务键列", bg=theme.SURFACE, size=9).pack(side="left")
        key_box = ttk.Combobox(cols_row, state="readonly", width=14, font=theme.font(10))
        key_box.pack(side="left", padx=(4, 10))
        key_box.bind("<<ComboboxSelected>>", lambda _e: self.set_columns(
            side, key_box.get(), self.state[side]["amount_box"].get()))
        self._label(cols_row, "金额列", bg=theme.SURFACE, size=9).pack(side="left")
        amount_box = ttk.Combobox(cols_row, state="readonly", width=14, font=theme.font(10))
        amount_box.pack(side="left", padx=(4, 0))
        amount_box.bind("<<ComboboxSelected>>", lambda _e: self.set_columns(
            side, key_box.get(), amount_box.get()))
        self.state[side]["key_box"], self.state[side]["amount_box"] = key_box, amount_box
        return card

    def pick(self, side):
        value = filedialog.askopenfilename(parent=self, title="选择要核对的 .xlsx 文件",
                                           filetypes=[("Excel 工作簿", "*.xlsx")])
        if value:
            return self.load(side, value)
        return None

    def load(self, side, path):
        """读取工作簿结构；列选择留空，不静默猜测键列或金额列。"""
        try:
            path = Path(path)
            digest = _digest(path)
            info = sheets.inspect_workbook(path)
        except (OSError, ValueError) as exc:
            self.status.configure(text=str(exc), fg=theme.BAD)
            return None
        expected = getattr(self, "resume_digests", {}).get(side)
        state = self.state[side]
        state.update(path=path, digest=digest, info=info, key="", amount="")
        state["path_var"].set(path.name)
        box = state["sheet_box"]
        names = [sheet["name"] + ("（隐藏）" if sheet["hidden"] else "") for sheet in info["sheets"]]
        box.configure(values=names)
        visible = next((sheet for sheet in info["sheets"] if not sheet["hidden"] and not sheet["empty"]),
                       info["sheets"][0])
        box.current(names.index(visible["name"] + ("（隐藏）" if visible["hidden"] else "")))
        self._sheet_changed(side)
        notes = []
        if info["has_hidden_sheet"]:
            notes.append("包含隐藏表：" + "、".join(info["hidden_sheets"]))
        if info["has_duplicate_columns"]:
            notes.append("表头含重复列名：" + "、".join(
                f"{item['sheet']}.{item['name']}" for item in info["duplicate_columns"]))
        state["sheet_info"].configure(text="；".join(notes) or f"共 {info['sheet_count']} 张工作表")
        self.status.configure(text=f"已读取{('左表' if side == 'left' else '右表')}：{path.name}", fg=theme.MUTED)
        if expected and expected != digest:
            self.status.configure(text="文件与上次不同，旧结果已失效。请重新选列并核对。", fg=theme.BAD)
        return info

    def _current_sheet(self, side):
        state = self.state[side]
        if not state["info"]:
            return None
        display = state["sheet_box"].get()
        name = display.removesuffix("（隐藏）")
        return next((sheet for sheet in state["info"]["sheets"] if sheet["name"] == name), None)

    def _sheet_changed(self, side):
        state = self.state[side]
        sheet = self._current_sheet(side)
        if sheet is None:
            return
        state["sheet"] = sheet["name"]
        candidates = sheet["header_row_candidates"] or [1]
        state["head_box"].configure(values=[f"第 {row} 行" for row in candidates])
        suggested = sheet["suggested_header_row"] if sheet["suggested_header_row"] in candidates else candidates[0]
        state["head_box"].current(candidates.index(suggested))
        state["preview"].configure(text=self._preview_text(sheet, suggested) + (
            "　" + sheet["header_hint"] if sheet["header_hint"] else ""))
        self._header_changed(side)

    def _preview_text(self, sheet, header_row):
        rows = []
        for index, row in enumerate(sheet["preview"][:3], 1):
            text = " | ".join("" if value is None else str(value) for value in row[:8])
            rows.append(f"第{index}行：{text}")
        return "\n".join(rows)

    def _invalidate(self):
        self.result = self.exported = None
        self.entries = []
        self.tree.delete(*self.tree.get_children())
        self.detail.configure(text="请重新核对后查看来源。")
        self.summary.configure(text="尚未对账")
        self.export_btn.set_enabled(False)

    def _header_changed(self, side):
        self._invalidate()
        state = self.state[side]
        sheet = self._current_sheet(side)
        if sheet is None:
            return
        try:
            row = int(str(state["head_box"].get()).replace("第", "").replace("行", "").strip())
        except ValueError:
            row = sheet["suggested_header_row"]
        state["header_row"] = row
        header = sheet["preview"][row - 1] if len(sheet["preview"]) >= row else []
        columns = []
        for index, value in enumerate(header, 1):
            name = "" if value is None else str(value).strip()
            if name:
                columns.append({"name": name, "index": index})
        counts = {}
        for item in columns:
            counts[item["name"]] = counts.get(item["name"], 0) + 1
        state["columns"] = columns
        state["duplicates"] = [name for name, count in counts.items() if count > 1]
        names = [item["name"] for item in columns]
        for box in (state["key_box"], state["amount_box"]):
            box.configure(values=names)
            box.set("")
        state["key"] = state["amount"] = ""

    def set_columns(self, side, key, amount):
        self._invalidate()
        state = self.state[side]
        state["key"], state["amount"] = str(key or "").strip(), str(amount or "").strip()
        if state["key_box"].get() != state["key"]:
            state["key_box"].set(state["key"])
        if state["amount_box"].get() != state["amount"]:
            state["amount_box"].set(state["amount"])

    def _check_source(self, side):
        state = self.state[side]
        if state["path"] is None:
            raise ValueError("请先为左表和右表选择文件。")
        try:
            current = _digest(state["path"])
        except OSError:
            raise ValueError("源文件已不在原位置，请重新选择。") from None
        if current != state["digest"]:
            raise ValueError("源文件已变化，请重新选择后再对账或导出。")

    def run_reconcile(self):
        """本地对账；失败时明确报错，不沿用旧结果冒充成功。"""
        try:
            self._check_source("left")
            self._check_source("right")
            picks = {}
            for side, title in SIDES:
                state = self.state[side]
                if not state["sheet"]:
                    raise ValueError(f"{title}尚未选择工作表。")
                if not state["key"] or not state["amount"]:
                    raise ValueError(f"{title}请明确选择业务键列和金额列。")
                if state["key"] == state["amount"]:
                    raise ValueError(f"{title}的键列和金额列不能相同。")
                if state["key"] in state["duplicates"] or state["amount"] in state["duplicates"]:
                    raise ValueError(f"{title}表头含重复列名，不能按名称选择，请先核对源表。")
                columns = [item["name"] for item in state["columns"]]
                sheets.validate_columns(columns, [state["key"], state["amount"]])
                rows = reconcile.read_table(state["path"], state["sheet"], state["header_row"])
                picks[side] = (state, rows)
            for side, _ in SIDES:
                self._check_source(side)
            left_state, left_rows = picks["left"]
            right_state, right_rows = picks["right"]
            result = reconcile.reconcile(left_rows, right_rows, left_state["key"], left_state["amount"],
                                         right_state["key"], right_state["amount"])
        except (OSError, ValueError) as exc:
            self.result = None
            self.entries = []
            self.tree.delete(*self.tree.get_children())
            self.export_btn.set_enabled(False)
            self.summary.configure(text="尚未对账")
            self.status.configure(text=str(exc), fg=theme.BAD)
            return None
        self.result = result
        self.entries = self._flatten(result)
        self.export_btn.set_enabled(True)
        counts = result["counts"]
        parts = [f"{reconcile.CATEGORY_LABELS[name]} {counts[name]}" for name in reconcile.CATEGORY_ORDER]
        self.summary.configure(text=" · ".join(parts) + f"　｜　左合计 {result['left_total']}　右合计 "
                                                         f"{result['right_total']}　差额 {result['difference']}")
        self.status.configure(text="对账完成（仅分类列示差异，不判断为错账）。", fg=theme.MUTED)
        self._fill_tree()
        store = getattr(self.app, "store", None)
        if getattr(store, "path", None) and not getattr(self.app, "loaded_subject", None):
            from . import tasks, routing
            pending = sum(counts[key] for key in reconcile.CATEGORY_ORDER if key != "matched")
            try:
                self.app.pending_task = tasks.save(store, {
                    "kind": "reconcile", "scope": "general", "goal": "核对两张表",
                    "input_fingerprint": {k: self.state[k]["digest"] for k, _ in SIDES},
                    "rule_version": "reconcile/1", "summary": "上次对账：" + " · ".join(parts),
                    "state": "needs_check" if pending else "done",
                    "next_step": "重新选择两张表和核对列",
                })
                routing.record(store, "local", task="reconcile", ok=True, pending=pending, operations=1)
            except OSError:
                self.status.configure(text="对账已完成，但未能保存进度。", fg=theme.BAD)
        return result

    @staticmethod
    def _flatten(result):
        rows = []
        categories = result["categories"]
        for name in reconcile.CATEGORY_ORDER:
            label = reconcile.CATEGORY_LABELS[name]
            for entry in categories[name]:
                if name in {"matched", "amount_diff"}:
                    rows.append({"category": name, "label": label, "key": entry["key"],
                                 "left_row": entry["left_row"], "right_row": entry["right_row"],
                                 "left_amount": entry["left_amount"], "right_amount": entry["right_amount"],
                                 "difference": entry["difference"], "entry": entry,
                                 "note": "左金额 - 右金额" if name == "amount_diff" else "金额一致"})
                elif name == "duplicate":
                    for side, key in (("left", "left_rows"), ("right", "right_rows")):
                        for item in entry[key]:
                            rows.append({"category": name, "label": label, "key": entry["key"],
                                         "left_row": item["row"] if side == "left" else "",
                                         "right_row": item["row"] if side == "right" else "",
                                         "left_amount": item["amount"] if side == "left" else "",
                                         "right_amount": item["amount"] if side == "right" else "",
                                         "difference": "", "entry": entry, "note": entry["reason"]})
                elif name in {"left_only", "right_only"}:
                    rows.append({"category": name, "label": label, "key": entry["key"],
                                 "left_row": entry["row"] if name == "left_only" else "",
                                 "right_row": entry["row"] if name == "right_only" else "",
                                 "left_amount": entry["amount"] if name == "left_only" else "",
                                 "right_amount": entry["amount"] if name == "right_only" else "",
                                 "difference": "", "entry": entry, "note": entry["reason"]})
                elif name == "missing_key":
                    rows.append({"category": name, "label": label, "key": "",
                                 "left_row": entry["row"] if entry["side"] == "left" else "",
                                 "right_row": entry["row"] if entry["side"] == "right" else "",
                                 "left_amount": entry["amount"] if entry["side"] == "left" else "",
                                 "right_amount": entry["amount"] if entry["side"] == "right" else "",
                                 "difference": "", "entry": entry, "note": entry["reason"]})
                else:
                    reason = entry.get("reason") or ("公式单元格：" + "、".join(entry.get("formula_columns", ()))
                                                     if name == "formula" else "金额无法确认")
                    rows.append({"category": name, "label": label, "key": entry.get("key", ""),
                                 "left_row": entry["row"] if entry["side"] == "left" else "",
                                 "right_row": entry["row"] if entry["side"] == "right" else "",
                                 "left_amount": "", "right_amount": "", "difference": "",
                                 "entry": entry, "note": reason})
        return rows

    def _fill_tree(self, category=None):
        self.tree.delete(*self.tree.get_children())
        self._visible = []
        for index, row in enumerate(self.entries):
            if category and row["category"] != category:
                continue
            left = " ".join(str(part) for part in (row["left_row"], row["left_amount"]) if part != "")
            right = " ".join(str(part) for part in (row["right_row"], row["right_amount"]) if part != "")
            diff = str(row["difference"]) if row["difference"] != "" else ""
            item = self.tree.insert("", "end", values=(row["label"], row["key"], left, right, diff, row["note"]))
            self._visible.append((item, row))

    def filter(self, category=None):
        """按分类筛选差异列表；None 或空表示全部。"""
        self._fill_tree(category or None)
        return len(self._visible)

    def _on_select(self, _event=None):
        selection = self.tree.selection()
        if not selection:
            return
        row = next((item for key, item in getattr(self, "_visible", []) if key == selection[0]), None)
        if row is not None:
            self.detail.configure(text=self.describe(row))

    def describe(self, row):
        """把一条差异还原为双方来源行与计算依据。"""
        entry = row["entry"]
        name = row["category"]
        if name in {"matched", "amount_diff"}:
            text = (f"键：{entry['key']}\n左表第 {entry['left_row']} 行：金额 {entry['left_amount']}\n"
                    f"右表第 {entry['right_row']} 行：金额 {entry['right_amount']}")
            if name == "amount_diff":
                text += f"\n计算依据：{entry['left_amount']} - {entry['right_amount']} = {entry['difference']}"
            else:
                text += "\n计算依据：两侧金额相等"
            return text
        if name == "duplicate":
            return f"键：{entry['key']}\n{entry['reason']}\n未强行配对，请人工核对重复行。"
        if name in {"left_only", "right_only"}:
            side = "左表" if name == "left_only" else "右表"
            return f"键：{entry['key']}\n{side}第 {entry['row']} 行：金额 {entry['amount']}\n说明：{entry['reason']}"
        if name == "missing_key":
            side = "左表" if entry["side"] == "left" else "右表"
            amount = "—" if entry["amount"] is None else entry["amount"]
            return f"{side}第 {entry['row']} 行：业务键为空，金额 {amount}\n说明：{entry['reason']}"
        side = "左表" if entry["side"] == "left" else "右表"
        if name == "formula":
            return (f"键：{entry.get('key', '')}\n{side}第 {entry['row']} 行：公式列 "
                    f"{'、'.join(entry.get('formula_columns', ()))}，未使用缓存值，不计入合计。")
        return f"键：{entry.get('key', '')}\n{side}第 {entry['row']} 行：金额无法确认（{entry.get('amount_raw')}）。"

    def _choose_export(self):
        folder = filedialog.askdirectory(parent=self, title="选择对账结果保存目录")
        if folder:
            return self.export_to(folder)
        return None

    def export_to(self, folder, basename="对账结果"):
        """导出并回读核对；源文件变化、目标冲突或失败都明确提示，不覆盖。"""
        if self.result is None:
            self.status.configure(text="请先完成对账再导出。", fg=theme.BAD)
            return None
        try:
            self._check_source("left")
            self._check_source("right")
            info = reconcile.export_reconciliation(self.result, Path(folder), basename=basename)
        except FileExistsError:
            self.status.configure(text="目标文件已存在，未覆盖。请更换保存目录或名称。", fg=theme.BAD)
            return None
        except InterruptedError:
            self.status.configure(text="导出已取消。", fg=theme.BAD)
            return None
        except (OSError, ValueError) as exc:
            self.status.configure(text=f"导出失败：{exc}", fg=theme.BAD)
            return None
        self.exported = info
        self.status.configure(text=f"已导出并回读核对：{Path(info['path']).name}"
                                   f"（汇总 {info['summary_rows']} 行，明细 {info['detail_rows']} 行）", fg=theme.OK)
        return info


def open_dialog(app):
    dialog = ReconcileDialog(app)
    dialog.focus_set()
    return dialog
