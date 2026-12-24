"""在 Windows 主窗口接收资源管理器投放的本地路径。"""

import os
from pathlib import Path


def install(app, receive):
    if os.name != "nt":
        return False
    import ctypes as c
    from ctypes.wintypes import HWND, UINT, WPARAM, LPARAM

    shell = c.WinDLL("shell32")
    controls = c.WinDLL("comctl32")
    callback = c.WINFUNCTYPE(LPARAM, HWND, UINT, WPARAM, LPARAM, WPARAM, WPARAM)
    controls.SetWindowSubclass.argtypes = HWND, callback, WPARAM, WPARAM
    controls.RemoveWindowSubclass.argtypes = HWND, callback, WPARAM
    controls.DefSubclassProc.argtypes = HWND, UINT, WPARAM, LPARAM
    controls.DefSubclassProc.restype = LPARAM
    shell.DragAcceptFiles.argtypes = HWND, c.c_int
    shell.DragQueryFileW.argtypes = WPARAM, UINT, c.c_wchar_p, UINT
    shell.DragFinish.argtypes = WPARAM,

    @callback
    def procedure(hwnd, message, wparam, lparam, key, data):
        if message == 0x0082:  # WM_NCDESTROY
            controls.RemoveWindowSubclass(hwnd, procedure, key)
        if message != 0x0233:  # WM_DROPFILES
            return controls.DefSubclassProc(hwnd, message, wparam, lparam)
        try:
            paths = []
            for index in range(shell.DragQueryFileW(wparam, 0xFFFFFFFF, None, 0)):
                size = shell.DragQueryFileW(wparam, index, None, 0) + 1
                buffer = c.create_unicode_buffer(size)
                if shell.DragQueryFileW(wparam, index, buffer, size):
                    paths.append(Path(buffer.value))
            if paths:
                app._post(lambda: receive(paths))
        finally:
            shell.DragFinish(wparam)
        return 0

    hwnd = int(app.wm_frame(), 0)
    if not controls.SetWindowSubclass(hwnd, procedure, 1, 0):
        return False
    app._drop_proc = procedure  # native callback 必须与窗口同寿命
    shell.DragAcceptFiles(hwnd, True)
    return True
