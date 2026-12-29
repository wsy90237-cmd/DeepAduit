"""对话结果卡：展示本地已验证的按月汇总 Excel 结果。

组件只读取传入的 result 字典，不启动外部程序、不联网、不读源文件；
打开、复制、带入下一问都由调用方注入的回调完成。
"""

from __future__ import annotations

import os
import tkinter as tk
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import theme


def _fmt_amount(value):
    if value is None or value == "":
        return "—"
    if isinstance(value, Decimal):
        return f"{value:,.2f}"
    try:
        return f"{Decimal(str(value)):,.2f}"
    except (InvalidOperation, ValueError):
        return str(value)


def build_summary(result):
    """摘要正文：优先用调用方给的 summary，否则按字段拼一句；不含完整路径与明细。"""
    result = result if isinstance(result, dict) else {}
    raw = result.get("summary")
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
    else:
        sheet = str(result.get("sheet") or "工作表").strip()
        group_col = result.get("group_column") or "分组"
        amount_col = result.get("amount_column") or "金额"
        rows = result.get("rows")
        groups = result.get("groups")
        total = _fmt_amount(result.get("total"))
        text = (f"{sheet} 已按月汇总（按{group_col}分组）：有效 {rows if rows is not None else '—'} 行，"
                f"{groups if groups is not None else '—'} 组，{amount_col}合计 {total}。")
        text += "已回读核对。" if result.get("verified") is True else "未核对，仅预览。"
    output = result.get("output")
    if output:
        raw_output = str(output)
        name = Path(raw_output).name
        if name and raw_output != name:
            text = text.replace(raw_output, name)
    return text


class ResultCard(theme.RoundCard):
    """白底圆角结果卡（RoundCard 即 tk.Frame 子类）。

    公开属性：summary（摘要正文）、verified、output_path、file_exists、can_open，
    以及 open_button / folder_button / copy_button / use_button。
    on_open / on_folder 接收已验证存在的绝对路径字符串；on_copy / on_use 只接收摘要正文。
    """

    COPY_FLASH_MS = 1400
    COPY_TEXT = "复制摘要"
    COPIED_TEXT = "已复制"

    def __init__(self, parent, result, *, on_open=None, on_folder=None, on_copy=None, on_use=None, pad=16):
        super().__init__(parent, pad=pad)
        result = result if isinstance(result, dict) else {}
        self.result = result
        self.summary = build_summary(result)
        self._on_open, self._on_folder = on_open, on_folder
        self._on_copy, self._on_use = on_copy, on_use
        self._copy_job = None
        self._wraps = []
        self._tile_labels = []

        self.verified = result.get("verified") is True
        raw_output = result.get("output")
        self.output_path = None
        if isinstance(raw_output, (str, os.PathLike)) and str(raw_output).strip():
            self.output_path = Path(str(raw_output).strip()).expanduser()
        self.file_exists = bool(self.output_path and self.output_path.is_file())
        self.can_open = self.verified and self.file_exists

        self._build()

    def _label(self, parent, text, *, fg=theme.INK, font=None, **options):
        return tk.Label(parent, text=text, bg=theme.SURFACE, fg=fg, font=font or theme.font(9),
                        anchor="w", justify="left", bd=0, padx=0, pady=0, highlightthickness=0,
                        **options)

    def _build(self):
        body = self.body
        body.columnconfigure(0, weight=1)
        surface = theme.SURFACE
        result = self.result
        gap = theme.px(self, 12)
        small_gap = theme.px(self, 8)
        tiny_gap = theme.px(self, 4)

        header = tk.Frame(body, bg=surface)
        header.grid(row=0, column=0, sticky="ew")
        header.columnconfigure(0, weight=1)
        self._label(header, "按月汇总 Excel", font=theme.font(11, weight="bold")).grid(
            row=0, column=0, sticky="w")
        self.status_pill = theme.Pill(
            header, "已回读核对" if self.verified else "未核对 · 仅预览",
            "ok" if self.verified else "warn")
        self.status_pill.grid(row=0, column=1, sticky="e", padx=(small_gap, 0))

        metrics = tk.Frame(body, bg=surface)
        metrics.grid(row=1, column=0, sticky="ew", pady=(gap, 0))
        for col in range(3):
            metrics.columnconfigure(col, weight=1, uniform="metric")
        group_col = str(result.get("group_column") or "分组")
        amount_col = str(result.get("amount_column") or "金额")
        rows = result.get("rows")
        groups = result.get("groups")
        cells = (
            ("有效行数", f"{rows if rows is not None else '—'} 行", theme.font(11, weight="bold")),
            (f"{group_col}分组", f"{groups if groups is not None else '—'} 组", theme.font(11, weight="bold")),
            (f"{amount_col}合计", _fmt_amount(result.get("total")),
             theme.font(16, weight="bold", family="display")),
        )
        for col, (caption, value, value_font) in enumerate(cells):
            cell = tk.Frame(metrics, bg=surface)
            cell.grid(row=0, column=col, sticky="nw", padx=(0, tiny_gap if col < 2 else 0))
            cap = self._label(cell, caption, fg=theme.MUTED, font=(theme.FAMILY["body"], 8))
            cap.pack(anchor="w")
            val = self._label(cell, value, font=value_font)
            val.pack(anchor="w", pady=(theme.px(self, 2), 0))
            self._tile_labels.extend((cap, val))
        for label in self._tile_labels:
            self._set_wrap(label, theme.px(self, 100))

        meta = tk.Frame(body, bg=surface)
        meta.grid(row=2, column=0, sticky="ew", pady=(gap, 0))
        meta.columnconfigure(1, weight=1)
        sheet = str(result.get("sheet") or "未命名工作表")
        if self.file_exists:
            file_text, file_tone = self.output_path.name, theme.INK
        elif self.output_path is not None:
            file_text, file_tone = "文件已不在原位置", theme.WARN
        else:
            file_text, file_tone = "未生成结果文件", theme.MUTED
        self.sheet_label = self._label(meta, sheet)
        self.file_label = self._label(meta, file_text, fg=file_tone)
        key_labels = []
        for row, (key, value_label) in enumerate((("来源表", self.sheet_label),
                                                  ("结果文件", self.file_label))):
            key_label = self._label(meta, key, fg=theme.MUTED)
            key_label.grid(row=row, column=0, sticky="nw", padx=(0, gap), pady=(0, tiny_gap))
            value_label.grid(row=row, column=1, sticky="ew", pady=(0, tiny_gap))
            key_labels.append(key_label)
        self._meta_indent = max(label.winfo_reqwidth() for label in key_labels) + gap
        self._wrap(self.sheet_label, lambda: self._meta_indent)
        self._wrap(self.file_label, lambda: self._meta_indent)

        items = result.get("items") or []
        self.items_label = None
        if isinstance(items, (list, tuple)) and items:
            shown = []
            for entry in items[:4]:
                try:
                    name, amount = entry
                except (TypeError, ValueError):
                    continue
                shown.append(f"{name} {_fmt_amount(amount)}")
            if shown:
                text = " · ".join(shown)
                if len(items) > 4:
                    text += f" 等 {len(items)} 组"
                self.items_label = self._label(body, text, fg=theme.MUTED)
                self.items_label.grid(row=3, column=0, sticky="ew", pady=(theme.px(self, 6), 0))
                self._wrap(self.items_label)

        self.note_label = None
        note, tone = "", theme.WARN
        if not self.verified:
            note = "仅预览：结果尚未回读核对，不提供打开文件。"
        elif self.output_path is None:
            note, tone = "未生成结果文件，不提供打开。", theme.MUTED
        if note:
            self.note_label = self._label(body, note, fg=tone)
            self.note_label.grid(row=4, column=0, sticky="ew", pady=(theme.px(self, 8), 0))
            self._wrap(self.note_label)

        actions = tk.Frame(body, bg=surface)
        actions.grid(row=5, column=0, sticky="ew", pady=(gap, 0))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        self.open_button = theme.Action(actions, "打开结果", self._open, icon="report", primary=True)
        self.folder_button = theme.Action(actions, "打开所在目录", self._open_folder, icon="folder")
        self.copy_button = theme.Action(actions, self.COPY_TEXT, self.copy_summary)
        self.use_button = theme.Action(actions, "带入下一问", self._use, icon="send")
        self.open_button.set_enabled(self.can_open and callable(self._on_open))
        self.folder_button.set_enabled(self.can_open and callable(self._on_folder))
        self.use_button.set_enabled(callable(self._on_use))
        gap_x = theme.px(self, 6)
        self.open_button.grid(row=0, column=0, sticky="w", padx=(0, gap_x), pady=(0, gap_x))
        self.folder_button.grid(row=0, column=1, sticky="w", padx=(gap_x, 0), pady=(0, gap_x))
        self.copy_button.grid(row=1, column=0, sticky="w", padx=(0, gap_x))
        self.use_button.grid(row=1, column=1, sticky="w", padx=(gap_x, 0))

        body.bind("<Configure>", self._fit_wrap, add="+")
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _wrap(self, label, indent=0):
        self._set_wrap(label, theme.px(self, 220))
        self._wraps.append((label, indent))

    @staticmethod
    def _set_wrap(label, width):
        try:
            label.configure(wraplength=max(60, int(width)))
        except tk.TclError:
            pass

    def _fit_wrap(self, event):
        width = max(120, event.width)
        slack = theme.px(self, 4)
        tile = max(60, (width - 2 * theme.px(self, 6) - 2 * slack) // 3)
        for label in self._tile_labels:
            self._set_wrap(label, tile)
        for label, indent in self._wraps:
            offset = indent() if callable(indent) else indent
            self._set_wrap(label, width - offset - slack)

    def _resolved_output(self):
        try:
            return str(self.output_path.resolve())
        except OSError:
            return str(self.output_path)

    def _open(self):
        if self.can_open and callable(self._on_open):
            self._on_open(self._resolved_output())

    def _open_folder(self):
        if self.can_open and callable(self._on_folder):
            self._on_folder(self._resolved_output())

    def _use(self):
        if callable(self._on_use):
            self._on_use(self.summary)

    def copy_summary(self):
        """复制摘要正文并短暂显示“已复制”；有 on_copy 交给调用方，否则写剪贴板。返回摘要文本。"""
        if callable(self._on_copy):
            self._on_copy(self.summary)
        else:
            try:
                self.clipboard_clear()
                self.clipboard_append(self.summary)
            except tk.TclError:
                pass
        self._set_copy_text(self.COPIED_TEXT)
        if self._copy_job is not None:
            try:
                self.after_cancel(self._copy_job)
            except tk.TclError:
                pass
        self._copy_job = self.after(self.COPY_FLASH_MS, self._restore_copy_text)
        return self.summary

    def _restore_copy_text(self):
        self._copy_job = None
        self._set_copy_text(self.COPY_TEXT)

    def _set_copy_text(self, text):
        try:
            self.copy_button.itemconfigure("label", text=text)
        except tk.TclError:
            pass

    def _on_destroy(self, event):
        if event.widget is self and self._copy_job is not None:
            try:
                self.after_cancel(self._copy_job)
            except tk.TclError:
                pass
            self._copy_job = None


def build(parent, result, **options):
    return ResultCard(parent, result, **options)
