"""界面设计令牌与通用部件（Claude 式暖白纸面）。

暖白画布、墨色正文、近黑主操作与陶土色强调。卡片只用发丝边框，
不用投影与渐变。克制的目的是让金额与结论成为页面上唯一抢眼的东西。
"""

from __future__ import annotations

import os
import weakref
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

# ---------- 颜色令牌 ----------
PAPER = "#FAF9F5"
PAPER_DEEP = "#EEEDE8"
SURFACE = "#FFFFFF"
SURFACE_ALT = "#F6F5F0"
INK = "#201F1D"
PRIMARY = "#1B1B1A"
PRIMARY_HOVER = "#353432"
INK_SOFT = "#41403C"
MUTED = "#67655F"
HAIRLINE = "#E4E2DC"
HAIRLINE_STRONG = "#C8C6BE"

ACCENT = "#A94D34"
ACCENT_DARK = "#943F29"
ACCENT_SOFT = "#F4E7DF"
ACCENT_QUIET = "#C08D77"

RAIL = "#F3F2ED"
RAIL_HOVER = "#EEEBE4"
RAIL_ACTIVE = "#EAE4DA"

OK, WARN, BAD, INFO = "#2F7552", "#8D6414", "#A33A2F", "#3E5F7A"
OK_SOFT, WARN_SOFT, BAD_SOFT, INFO_SOFT = "#EAF4EE", "#FBF1DD", "#FAE9E5", "#EBF1F7"

STATUS = {"ok": OK, "warn": WARN, "bad": BAD, "info": INFO, "muted": MUTED}
STATUS_SOFT = {"ok": OK_SOFT, "warn": WARN_SOFT, "bad": BAD_SOFT, "info": INFO_SOFT, "muted": PAPER_DEEP}

ROW_HEIGHT = 34

_BODY = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI")
_DISPLAY = ("Noto Serif SC", "Source Han Serif SC", "思源宋体", "宋体", "Georgia", "Times New Roman")
_LATIN = ("Georgia", "Times New Roman", "宋体")
_MONO = ("Cascadia Mono", "Consolas", "Courier New")

FAMILY = {"body": _BODY[0], "display": _DISPLAY[0], "latin": _LATIN[0], "mono": _MONO[0]}
_REDUCED = None


def guard_window_timers(window):
    """Cancel this window's Tk timers before Tkinter deletes their Python commands."""
    if getattr(window, "_attesta_timer_guard", False):
        return

    def on_destroy(event):
        if event.widget is not window:
            return
        commands = set(window._tclCommands or ())
        for job in window.tk.splitlist(window.tk.call("after", "info")):
            script, _kind = window.tk.splitlist(window.tk.call("after", "info", job))
            if str(script) in commands:
                # destroy() will release the registered command itself.
                window.tk.call("after", "cancel", job)

    window.bind("<Destroy>", on_destroy, add="+")
    window._attesta_timer_guard = True


def _control_surfaces(root, style):
    """只绘制可伸缩的圆角底图。文字、选择、键盘与输入法仍由 ttk 处理。"""
    if "Paper.border" in style.element_names():
        return
    from PIL import Image, ImageDraw, ImageTk
    radius = px(root, 9)
    side = radius * 2 + 3
    images = root._surface_images = {}

    def plate(fill, stroke):
        key = fill, stroke
        if key not in images:
            size = side * 4
            image = Image.new("RGBA", (size, size))
            ImageDraw.Draw(image).rounded_rectangle(
                (0, 0, size - 1, size - 1), radius * 4, fill, stroke, width=4)
            images[key] = ImageTk.PhotoImage(image.resize((side, side), Image.Resampling.LANCZOS), master=root)
        return images[key]

    def surface(name, fill, edge, hover, focus):
        style.element_create(name, "image", plate(fill, edge),
                             ("disabled", plate(PAPER_DEEP, PAPER_DEEP)),
                             ("focus", plate(fill, focus)),
                             ("active", plate(hover, HAIRLINE_STRONG if edge == HAIRLINE else hover)),
                             border=radius + 1, padding=1, sticky="nsew")

    surface("Paper.border", SURFACE, HAIRLINE, SURFACE_ALT, INK_SOFT)
    surface("Primary.border", PRIMARY, PRIMARY, PRIMARY_HOVER, ACCENT)
    surface("Quiet.border", None, None, PAPER_DEEP, INK_SOFT)
    surface("Paper.field", SURFACE_ALT, HAIRLINE, SURFACE, INK_SOFT)
    for name, border in (("TButton", "Paper"), ("Accent.TButton", "Primary"),
                         ("Ghost.TButton", "Quiet"), ("Quiet.TButton", "Quiet"),
                         ("CardQuiet.TButton", "Quiet")):
        style.layout(name, [(border + ".border", {"sticky": "nswe", "children": [
            ("Button.padding", {"sticky": "nswe", "children": [("Button.label", {"sticky": "nswe"})]})]})])
    style.layout("TEntry", [("Paper.field", style.layout("TEntry")[0][1])])
    arrow = Image.new("RGBA", (side * 4, side * 4))
    ImageDraw.Draw(arrow).line([(side, 1.55 * side), (2 * side, 2.55 * side), (3 * side, 1.55 * side)],
                               fill=INK_SOFT, width=px(root, 5), joint="curve")
    images["arrow"] = ImageTk.PhotoImage(arrow.resize((side, side), Image.Resampling.LANCZOS), master=root)
    style.element_create("Paper.downarrow", "image", images["arrow"])
    style.layout("TCombobox", [("Paper.field", {"sticky": "nswe", "children": [
        ("Paper.downarrow", {"side": "right", "sticky": "ns"}),
        ("Combobox.padding", {"sticky": "nswe", "children": [("Combobox.textarea", {"sticky": "nswe"})]})]})])


def install(root):
    """解析本机字体并安装 ttk 样式；重复调用只更新一次。"""
    guard_window_timers(root)
    try:
        available = set(tkfont.families(root))
    except tk.TclError:
        available = set()
    for key, candidates in (("body", _BODY), ("display", _DISPLAY), ("latin", _LATIN), ("mono", _MONO)):
        FAMILY[key] = next((name for name in candidates if name in available), candidates[0])
    root.configure(bg=PAPER)
    # 下拉列表与 Listbox 由 Tk 自己创建，样式只能走 option 数据库；
    # 不设的话弹出层仍是系统灰底黑字，与纸面脱节。
    for option, value in (
        ("*TCombobox*Listbox.background", SURFACE),
        ("*TCombobox*Listbox.foreground", INK),
        ("*TCombobox*Listbox.selectBackground", ACCENT_SOFT),
        ("*TCombobox*Listbox.selectForeground", INK),
        ("*TCombobox*Listbox.borderWidth", 1),
        ("*TCombobox*Listbox.highlightThickness", 0),
        ("*TCombobox*Listbox.font", (FAMILY["body"], 11)),
        ("*Listbox.background", SURFACE),
        ("*Listbox.foreground", INK),
        ("*Listbox.selectBackground", ACCENT_SOFT),
        ("*Listbox.selectForeground", INK),
        ("*Listbox.highlightThickness", 1),
        ("*Listbox.highlightBackground", HAIRLINE),
        ("*Listbox.highlightColor", ACCENT),
        ("*Listbox.borderWidth", 0),
    ):
        try:
            root.option_add(option, value)
        except tk.TclError:
            continue
    style = ttk.Style(root)
    style.theme_use("clam")
    _control_surfaces(root, style)
    style.configure(".", font=(FAMILY["body"], 11), background=PAPER, foreground=INK)
    style.configure("TFrame", background=PAPER)
    style.configure("TLabel", background=PAPER, foreground=INK)
    style.configure("Card.TFrame", background=SURFACE)
    style.configure("Card.TLabel", background=SURFACE, foreground=MUTED)
    style.configure("Card.TRadiobutton", background=SURFACE, foreground=INK, focuscolor=SURFACE,
                    font=(FAMILY["body"], 11))
    style.map("Card.TRadiobutton", background=[("active", SURFACE)])
    style.configure("Card.TCheckbutton", background=SURFACE, foreground=INK, focuscolor=SURFACE,
                    font=(FAMILY["body"], 11))
    style.map("Card.TCheckbutton", background=[("active", SURFACE)])
    style.configure("TEntry", fieldbackground=SURFACE, bordercolor=HAIRLINE, lightcolor=HAIRLINE,
                    darkcolor=HAIRLINE, insertcolor=INK, padding=6, relief="flat")
    style.map("TEntry", bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)], fieldbackground=[("readonly", SURFACE_ALT),
                                                             ("disabled", PAPER_DEEP)],
              foreground=[("disabled", MUTED)])
    style.configure("TCombobox", fieldbackground=SURFACE, background=SURFACE, bordercolor=HAIRLINE,
                    lightcolor=HAIRLINE, darkcolor=HAIRLINE, arrowcolor=MUTED, padding=5, relief="flat")
    style.map("TCombobox", fieldbackground=[("readonly", SURFACE)],
              bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)], arrowcolor=[("active", ACCENT)],
              fieldforeground=[("readonly", INK)])
    style.configure("TButton", background=SURFACE, foreground=INK, borderwidth=1,
                    bordercolor=HAIRLINE, lightcolor=HAIRLINE, darkcolor=HAIRLINE,
                    focusthickness=1, focuscolor=ACCENT, padding=(12, 6), relief="flat",
                    font=(FAMILY["body"], 11))
    style.map("TButton",
              background=[("pressed", PAPER_DEEP), ("active", SURFACE_ALT)],
              bordercolor=[("active", HAIRLINE_STRONG)],
              foreground=[("disabled", MUTED)])
    style.configure("TMenubutton", background=SURFACE, foreground=INK, borderwidth=1,
                    bordercolor=HAIRLINE, lightcolor=HAIRLINE, darkcolor=HAIRLINE, arrowcolor=MUTED,
                    padding=(10, 6), relief="flat", font=(FAMILY["body"], 11))
    style.map("TMenubutton", background=[("active", SURFACE_ALT)], bordercolor=[("active", HAIRLINE_STRONG)])
    style.configure("Accent.TButton", background=SURFACE, foreground="#FFFFFF", borderwidth=0,
                    padding=(14, 7), font=(FAMILY["body"], 11))
    style.map("Accent.TButton", background=[("pressed", SURFACE), ("active", SURFACE)],
              foreground=[("disabled", MUTED)])
    style.configure("Ghost.TButton", background=SURFACE, foreground=ACCENT, borderwidth=0,
                    padding=(8, 4))
    style.map("Ghost.TButton", background=[("active", ACCENT_SOFT)], foreground=[("disabled", MUTED)])
    style.configure("Quiet.TButton", background=PAPER, foreground=INK_SOFT, borderwidth=0,
                    padding=(10, 6))
    style.map("Quiet.TButton", background=[("active", PAPER_DEEP)], foreground=[("active", INK)])
    # 卡片（白底）里的轻按钮：底色跟卡片一致，不出现纸色色块。
    style.configure("CardQuiet.TButton", background=SURFACE, foreground=INK_SOFT, borderwidth=0,
                    padding=(10, 6))
    style.map("CardQuiet.TButton", background=[("active", SURFACE_ALT)], foreground=[("active", INK)])
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=INK,
                    borderwidth=0, rowheight=px(root, ROW_HEIGHT), font=(FAMILY["body"], 11))
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
    style.configure("Treeview.Heading", anchor="w", background=SURFACE_ALT, foreground=INK_SOFT, relief="flat",
                    bordercolor=SURFACE_ALT, darkcolor=SURFACE_ALT, lightcolor=SURFACE_ALT, borderwidth=0,
                    font=(FAMILY["body"], 10, "bold"), padding=(8, 8))
    style.map("Treeview.Heading", background=[("active", PAPER_DEEP)])
    style.map("Treeview", background=[("selected", ACCENT_SOFT)], foreground=[("selected", INK)])
    # clam 自带的槽色与箭头会盖掉 troughcolor，这里显式声明，滚动条才和纸面一致。
    for bar in ("Vertical.TScrollbar", "Horizontal.TScrollbar"):
        style.configure(bar, background=HAIRLINE, troughcolor=SURFACE_ALT, bordercolor=SURFACE_ALT,
                        darkcolor=HAIRLINE, lightcolor=PAPER, arrowcolor=MUTED, gripcount=0,
                        borderwidth=0, relief="flat", arrowsize=px(root, 12), width=px(root, 9))
        style.map(bar, background=[("active", HAIRLINE_STRONG), ("pressed", HAIRLINE_STRONG)],
                  arrowcolor=[("active", ACCENT), ("pressed", ACCENT)],
                  bordercolor=[("active", HAIRLINE_STRONG)])
    style.configure("TProgressbar", background=ACCENT, troughcolor=PAPER_DEEP, borderwidth=0,
                    thickness=3)
    return style


def font(size=9, *, weight="normal", family="body"):
    return (FAMILY[family], max(10, size), weight)


def grid_tree(tree, parent, *, horizontal=False):
    parent.columnconfigure(0, weight=1)
    parent.rowconfigure(0, weight=1)
    tree.grid(row=0, column=0, sticky="nsew")
    vertical = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
    vertical.grid(row=0, column=1, sticky="ns")
    def sync(scroll, first, last):
        scroll.set(first, last)
        if float(first) == 0 and float(last) == 1:
            scroll.grid_remove()
        elif not scroll.winfo_manager():
            scroll.grid()

    tree.configure(yscrollcommand=lambda a, b: sync(vertical, a, b))
    if horizontal:
        bar = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview)
        bar.grid(row=1, column=0, sticky="ew")
        tree.configure(xscrollcommand=lambda a, b: sync(bar, a, b))


# ---------- 分辨率 / 缩放适配 ----------
# Tk 的几何参数是物理像素，字号按 DPI 放大。设计稿以 96 DPI 为准，
# 因此所有写死的像素常量都要经过 px() 换算，否则 125% / 150% 缩放下必然裁切。
BASE_DPI = 96.0


def ui_scale(root):
    """当前屏幕的界面缩放比（96 DPI = 1.0），限制在 0.8–2.0 之间。"""
    try:
        dpi = float(root.winfo_fpixels("1i"))
    except (tk.TclError, ValueError):
        dpi = BASE_DPI
    if dpi <= 0:
        dpi = BASE_DPI
    return min(2.0, max(0.8, dpi / BASE_DPI))


def px(root, value):
    """设计像素 → 当前缩放下的屏幕像素。"""
    return max(1, int(round(value * ui_scale(root))))


def work_area(root):
    """主显示器可用工作区（已扣任务栏），取不到时退回整屏尺寸。"""
    try:
        from ctypes import byref, windll
        from ctypes.wintypes import RECT

        rect = RECT()
        if windll.user32.SystemParametersInfoW(0x0030, 0, byref(rect), 0):
            width, height = rect.right - rect.left, rect.bottom - rect.top
            if width > 320 and height > 240:
                return width, height
    except (AttributeError, OSError, ValueError):
        pass
    return root.winfo_screenwidth(), root.winfo_screenheight()


# 最近一次由框架设定的窗口外框位置。Tk 的 geometry("WxH+X+Y") 用的是**外框**原点，
# 而 winfo_rootx/rooty 返回**客户区**原点（实测相差 8/31px）；若拿后者算「保持中心」，
# 每修正一次窗口就会右移 8、下移 31。这里把设定值记下来，测量不到时用它兜底。
_PLACEMENT = weakref.WeakKeyDictionary()


def remember_placement(window, x, y, width, height):
    """记录本模块给窗口设定的外框位置；窗口销毁后自动消失。"""
    try:
        _PLACEMENT[window] = (int(x), int(y), int(width), int(height))
    except (TypeError, ValueError, tk.TclError):
        pass


def last_placement(window):
    """取回上次设定的外框 (x, y, 宽, 高)；没有记录时返回 None。"""
    try:
        return _PLACEMENT.get(window)
    except (TypeError, tk.TclError):
        return None


def fit_window(window, width, height, *, min_width=0, min_height=0, margin=12, fit_content=False):
    """把窗口限制在可用工作区内并居中，返回最终 (宽, 高)。

    小屏（1366×768）或 150% 缩放时，固定尺寸对话框会超出屏幕导致按钮点不到；
    这里以工作区为上界，同时把 minsize 一并收紧。fit_content=True 时按内容收紧高度，
    避免表单类对话框下方留一大片空白。
    """
    guard_window_timers(window)
    area_w, area_h = work_area(window)
    limit_w, limit_h = max(320, area_w - margin * 2), max(240, area_h - margin * 2)
    final_w = min(max(px(window, width), 320), limit_w)
    final_h = min(max(px(window, height), 240), limit_h)
    if fit_content:
        try:
            window.update_idletasks()
            final_h = min(final_h, max(240, window.winfo_reqheight() + px(window, 8)))
        except tk.TclError:
            pass
    if min_width or min_height:
        window.minsize(min(px(window, min_width) if min_width else 0, final_w),
                       min(px(window, min_height) if min_height else 0, final_h))
    left = max(0, (area_w - final_w) // 2)
    top = max(0, (area_h - final_h) // 2)
    window.geometry(f"{final_w}x{final_h}+{left}+{top}")
    remember_placement(window, left, top, final_w, final_h)
    try:
        window.after_idle(lambda: bring_to_front(window))
    except tk.TclError:
        pass
    return final_w, final_h


def bring_to_front(window):
    """把弹窗带到最前并取得焦点：Windows 上从后台线程触发的对话框常落在主窗口后面。"""
    try:
        if not window.winfo_exists():
            return
        window.deiconify()
        window.lift()
        window.attributes("-topmost", True)
        window.focus_force()
        window.after(400, lambda: window.winfo_exists() and window.attributes("-topmost", False))
    except tk.TclError:
        pass


def wrap_to_parent(label, *, ratio=1.0, minimum=160, padding=0):
    """让换行宽度跟随父容器，避免固定 wraplength 在大/小屏上过宽或过窄。"""

    def resize(event):
        width = int((event.width - padding) * ratio)
        if width >= minimum:
            try:
                label.configure(wraplength=width)
            except tk.TclError:
                pass

    target = label.master
    target.bind("<Configure>", resize, add="+")
    return label


def fit_columns(tree, spec, *, minimum=56):
    """按控件实际宽度等比分配 Treeview 列宽。

    固定像素列宽在 125%/150% 缩放或窄窗口下会把「差额」「来源科目」挤没，
    这里保留设计稿的比例，宽度随窗口变化重算。
    """
    total = float(sum(spec.values())) or 1.0

    def resize(event):
        width = event.width
        if width < minimum * 2:
            return
        for key, weight in spec.items():
            try:
                tree.column(key, width=max(minimum, int(width * weight / total)))
            except tk.TclError:
                return

    tree.bind("<Configure>", resize, add="+")
    return tree


def style_window_caption(window):
    if window.tk.call("tk", "windowingsystem") != "win32":
        return
    from ctypes import byref, sizeof, windll
    from ctypes.wintypes import DWORD, HWND, UINT

    try:
        ancestor = windll.user32.GetAncestor
        ancestor.argtypes = (HWND, UINT)
        ancestor.restype = HWND
        handle = ancestor(window.winfo_id(), 2)
        if not handle:
            return
        border_color, caption_color, text_color = 34, 35, 36
        for attribute, value in ((border_color, HAIRLINE), (caption_color, PAPER), (text_color, INK)):
            color = DWORD(int.from_bytes(bytes.fromhex(value[1:]), "little"))
            windll.dwmapi.DwmSetWindowAttribute(HWND(handle), attribute, byref(color), sizeof(color))
    except (AttributeError, OSError):
        return


def mono(size=9, *, weight="normal"):
    return (FAMILY["mono"], size, weight)


def color_for(status):
    return STATUS.get(status, MUTED)


def soft_for(status):
    return STATUS_SOFT.get(status, PAPER_DEEP)


class RoundCard(tk.Frame):
    """圆角底图不参与布局，尺寸由正文和留白决定。"""

    def __init__(self, parent, *, pad=18, bg=SURFACE, hover=False):
        paper = parent.cget("bg") if isinstance(parent, (tk.Frame, tk.Canvas, tk.Toplevel, tk.Tk)) else PAPER
        super().__init__(parent, bg=paper, bd=0, highlightthickness=1,
                         highlightbackground=paper, highlightcolor=paper)
        plate = tk.Canvas(self, bg=paper, bd=0, highlightthickness=0, takefocus=False)
        plate.place(relwidth=1, relheight=1)
        self.body = tk.Frame(self, bg=bg)
        pad = max(6, pad)
        self.body.pack(fill="both", expand=True, padx=pad, pady=pad)

        def draw(event):
            plate.delete("card")
            rounded_rect(plate, 0, 0, event.width - 1, event.height - 1, min(px(self, 16), pad * 2),
                         fill=bg, outline=HAIRLINE, tags="card")

        plate.bind("<Configure>", draw)
        if hover:
            self.bind("<Enter>", lambda _event: plate.itemconfigure("card", outline=HAIRLINE_STRONG))
            self.bind("<Leave>", lambda _event: plate.itemconfigure("card", outline=HAIRLINE))


def _mix(start, end, ratio):
    left = [int(start[index:index + 2], 16) for index in (1, 3, 5)]
    right = [int(end[index:index + 2], 16) for index in (1, 3, 5)]
    return "#" + "".join(f"{round(a + (b - a) * ratio):02x}" for a, b in zip(left, right))


# ---------- 动效 ----------
def motion_enabled():
    """尊重系统「减少动画」设置；测试可用环境变量强制关闭。"""
    global _REDUCED
    if _REDUCED is not None:
        return _REDUCED
    if os.environ.get("DEEPAUDIT_REDUCED_MOTION") == "1":
        _REDUCED = False
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop\WindowMetrics") as key:
            _REDUCED = str(winreg.QueryValueEx(key, "MinAnimate")[0]) == "1"
    except (OSError, ImportError):
        _REDUCED = True
    return _REDUCED


def _alive(widget):
    try:
        return bool(widget.winfo_exists())
    except tk.TclError:
        return False


def _later(widget, milliseconds, func, *args):
    """把回调挂到顶层窗口：子控件销毁后不会留下无效的 after 命令。"""
    try:
        host = widget.winfo_toplevel()
    except tk.TclError:
        return
    try:
        host.after(milliseconds, func, *args)
    except tk.TclError:
        pass


def fade(widget, *, start=None, end=None, steps=5, interval=24, attribute="bg", done=None):
    """按帧插值背景色，制造极轻的淡入；终点取组件自身底色。"""
    if end is None:
        try:
            end = widget.cget(attribute)
        except tk.TclError:
            end = SURFACE
    if start is None:
        start = _mix(end, "#000000", 0.04)
    if not motion_enabled():
        try:
            widget.configure(**{attribute: end})
        except tk.TclError:
            pass
        if done:
            done()
        return

    def step(index):
        if not _alive(widget):
            return
        try:
            widget.configure(**{attribute: _mix(start, end, index / steps)})
        except tk.TclError:
            return
        if index >= steps:
            if done:
                done()
            return
        _later(widget, interval, step, index + 1)

    step(0)


def reveal(widgets, *, delay=0, stagger=40, steps=5, interval=24):
    """入场编排：一组卡片错峰淡入，总时长控制在 250ms 内。"""
    for index, widget in enumerate(widgets):
        _later(widget, delay + index * stagger,
               lambda item=widget: fade(item, steps=steps, interval=interval))


def glide(widget, *, axis="y", to=0, steps=6, interval=16):
    """导航指示条滑动：只改 place 坐标，不触发布局重排。"""
    if not motion_enabled():
        widget.place_configure(**{axis: to})
        return
    info = widget.place_info()
    try:
        start = int(float(info.get(axis, 0)))
    except (TypeError, ValueError):
        start = 0
    if start == to:
        return

    def step(index):
        if not _alive(widget):
            return
        value = round(start + (to - start) * (index / steps))
        try:
            widget.place_configure(**{axis: value})
        except tk.TclError:
            return
        if index < steps:
            _later(widget, interval, step, index + 1)

    step(1)


# ---------- 通用部件 ----------
class StatTile(tk.Frame):
    """指标块：一个数字 + 一个短标签；说明文字只在调用方明确需要时才出现。"""

    def __init__(self, parent, title, value="—", hint=""):
        super().__init__(parent, bg=parent.cget("bg"))
        tk.Label(self, text=title, bg=self.cget("bg"), fg=MUTED,
                 font=(FAMILY["body"], 8), anchor="w").pack(anchor="w")
        self.value = tk.Label(self, text=value, bg=self.cget("bg"), fg=INK,
                              font=(FAMILY["display"], 30, "bold"), anchor="w")
        self.value.pack(anchor="w", pady=(2, 0))
        self.hint = None
        if hint:
            self._hint_label(hint)

    def _hint_label(self, hint):
        if self.hint is None:
            self.hint = tk.Label(self, text=hint, bg=self.cget("bg"), fg=MUTED,
                                 font=(FAMILY["body"], 8), anchor="w", justify="left",
                                 wraplength=230)
            self.hint.pack(anchor="w")
        else:
            self.hint.configure(text=hint)

    def update_value(self, value, hint=None, tone=None):
        self.value.configure(text=str(value), fg=tone or INK)
        if hint:
            self._hint_label(hint)


# ---------- 线性图标与小部件 ----------
# 图标按 24×24 网格写成折线，画在 Canvas 上随 DPI 缩放；不依赖图片文件或 emoji 字体。
ICONS = {
    "write": [[(4, 16), (16, 4), (20, 8), (8, 20), (3, 21), (4, 16)], [(13, 7), (17, 11)]],
    "tb": [[(3, 10), (12, 3), (21, 10), (21, 20), (15, 20), (15, 14), (9, 14), (9, 20), (3, 20), (3, 10)]],
    "agent": [[(3, 5), (21, 5), (21, 17), (10, 17), (5, 21), (5, 17), (3, 17), (3, 5)]],
    "papers": [[(3, 4), (21, 4), (21, 20), (3, 20), (3, 4)], [(3, 9), (21, 9)],
               [(3, 14.5), (21, 14.5)], [(10, 9), (10, 20)]],
    "plus": [[(12, 4), (12, 20)], [(4, 12), (20, 12)]],
    "send": [[(12, 20), (12, 4)], [(5, 11), (12, 4), (19, 11)]],
    "folder": [[(2, 5), (10, 5), (12, 8), (22, 8), (22, 19), (2, 19), (2, 5)]],
    "panel": [[(3, 4), (21, 4), (21, 20), (3, 20), (3, 4)], [(10, 4), (10, 20)]],
    "notes": [[(5, 4), (19, 4), (19, 20), (5, 20), (5, 4)], [(9, 4), (9, 20)], [(12, 9), (16, 9)],
              [(12, 13), (16, 13)]],
    "report": [[(4, 20), (20, 20)], [(7, 20), (7, 13)], [(12, 20), (12, 7)], [(17, 20), (17, 11)]],
    "security": [[(12, 2), (12, 5)], [(12, 19), (12, 22)], [(2, 12), (5, 12)], [(19, 12), (22, 12)],
                 [(4.9, 4.9), (7, 7)], [(17, 17), (19.1, 19.1)], [(4.9, 19.1), (7, 17)], [(17, 7), (19.1, 4.9)]],
}
_ICON_CIRCLES = {"security": (12, 12, 3.2)}


def draw_icon(canvas, name, x, y, size, color, *, tag="icon"):
    """在 (x, y) 处画一个 size×size 的线性图标，返回 tag 便于整体换色。"""
    scale = size / 24.0
    width = max(1.0, 1.6 * scale)
    for line in ICONS.get(name, ()):
        points = [coord for px_, py_ in line for coord in (x + px_ * scale, y + py_ * scale)]
        canvas.create_line(*points, fill=color, width=width, capstyle="round",
                           joinstyle="round", tags=(tag,))
    if name in _ICON_CIRCLES:
        cx, cy, r = _ICON_CIRCLES[name]
        canvas.create_oval(x + (cx - r) * scale, y + (cy - r) * scale, x + (cx + r) * scale,
                           y + (cy + r) * scale, outline=color, width=width, tags=(tag,))
    return tag


def rounded_rect(canvas, x1, y1, x2, y2, radius, **options):
    """Canvas 上的圆角矩形（平滑多边形）；用于导航选中态、标签与进度条。"""
    radius = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    # Sample quarter circles directly. Tk spline smoothing halves the apparent radius.
    r = radius
    points = []
    arc = ((1, 0), (.981, .195), (.924, .383), (.831, .556), (.707, .707),
           (.556, .831), (.383, .924), (.195, .981), (0, 1))
    for x, y, dx, dy in ((x2-r, y2-r, 1, 1), (x1+r, y2-r, -1, 1),
                         (x1+r, y1+r, -1, -1), (x2-r, y1+r, 1, -1)):
        for a, b in arc if dx == dy else reversed(arc):
            points.extend((x + dx*r*a, y + dy*r*b))
    return canvas.create_polygon(points, **options)


class Action(tk.Canvas):
    """可键盘操作的紧凑圆角按钮。"""

    def __init__(self, parent, text, command, *, icon="", primary=False, quiet=False):
        label_font = font(10)
        height = px(parent, 34)
        size = px(parent, 17 if text else 21) if icon else 0
        left = px(parent, 13) if text else (height - size) / 2
        offset = left + size + (px(parent, 7) if icon else 0)
        width = offset + tkfont.Font(root=parent, font=label_font).measure(text) + left if text else height
        super().__init__(parent, width=width, height=height, bg=parent.cget("bg"), bd=0,
                         highlightthickness=0, cursor="hand2", takefocus=1)
        self.command = command
        base = PRIMARY if primary else parent.cget("bg") if quiet else SURFACE_ALT
        edge = "" if primary or quiet else HAIRLINE
        ink = SURFACE if primary else INK_SOFT
        self._base, self._edge, self._ink = base, edge, ink
        self._enabled = True
        shape = self._shape = rounded_rect(self, 1, 1, width - 1, height - 1,
                                           px(self, 10) if primary else height / 2,
                                           fill=base, outline=edge)
        if icon:
            draw_icon(self, icon, left, (height - size) / 2, size, ink)
        if text:
            self.create_text(offset, height / 2, text=text, anchor="w", font=label_font, fill=ink,
                             tags=("label",))
        self.bind("<Enter>", lambda e: self._enabled and self.itemconfigure(
            shape, fill=PRIMARY_HOVER if primary else PAPER_DEEP))
        self.bind("<Leave>", lambda e: self._enabled and self.itemconfigure(shape, fill=base))
        self.bind("<FocusIn>", lambda e: self.itemconfigure(shape, outline=ACCENT if primary else INK))
        self.bind("<FocusOut>", lambda e: self.itemconfigure(shape, outline=edge))
        for event in ("<ButtonRelease-1>", "<Return>", "<space>"):
            self.bind(event, lambda e: self.invoke())

    def set_enabled(self, enabled):
        """切换可用态：不可用时降为暖灰底与灰字，不响应悬停。点击仍由命令自身校验。"""
        enabled = bool(enabled)
        if enabled == self._enabled:
            return
        self._enabled = enabled
        self.configure(cursor="hand2" if enabled else "arrow")
        fill = self._base if enabled else PAPER_DEEP
        ink = self._ink if enabled else MUTED
        self.itemconfigure(self._shape, fill=fill, outline=self._edge if enabled else "")
        self.itemconfigure("icon", fill=ink)
        self.itemconfigure("label", fill=ink)

    def invoke(self):
        if self.cget("state") != "disabled":
            return self.command()


class Pill(tk.Label):
    """状态标签：软底色 + 同色系文字，只写事实（“已核 4/4”“待确认”）。"""

    def __init__(self, parent, text="", tone="muted"):
        super().__init__(parent, text=text, padx=8, pady=1, bd=0,
                         font=(FAMILY["body"], 8))
        self.set(text, tone)

    def set(self, text, tone="muted"):
        self.configure(text=text, bg=soft_for(tone), fg=color_for(tone) if tone != "muted" else MUTED)


class Meter(tk.Frame):
    """一行“名称 · 用量”加细进度条；用于 Agent 预算。"""

    def __init__(self, parent, title):
        bg = parent.cget("bg")
        super().__init__(parent, bg=bg)
        top = tk.Frame(self, bg=bg)
        top.pack(fill="x")
        tk.Label(top, text=title, bg=bg, fg=MUTED, font=(FAMILY["body"], 8)).pack(side="left")
        self.value = tk.Label(top, text="—", bg=bg, fg=MUTED, font=(FAMILY["mono"], 8))
        self.value.pack(side="right")
        self.bar = tk.Canvas(self, height=6, bg=bg, highlightthickness=0, bd=0)
        self.bar.pack(fill="x", pady=(4, 0))
        self._ratio = 0.0
        self.bar.bind("<Configure>", lambda _event: self._paint())

    def set_usage(self, used, limit, text=None):
        try:
            ratio = 0.0 if not limit else max(0.0, min(1.0, float(used) / float(limit)))
        except (TypeError, ValueError):
            ratio = 0.0
        self._ratio = ratio
        self.value.configure(text=text if text is not None else f"{used} / {limit}")
        self._paint()

    def _paint(self):
        canvas = self.bar
        canvas.delete("all")
        width = max(1, canvas.winfo_width())
        rounded_rect(canvas, 0, 0, width, 6, 3, fill=PAPER_DEEP, outline="")
        if self._ratio > 0:
            tone = BAD if self._ratio >= 0.9 else ACCENT
            rounded_rect(canvas, 0, 0, max(6, width * self._ratio), 6, 3, fill=tone, outline="")
