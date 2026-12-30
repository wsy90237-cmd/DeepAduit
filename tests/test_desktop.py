"""Synthetic Windows controls in a separate process, no user windows or external services."""
import subprocess
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from tb_autofill import desktop, permissions


FORM = r"""
import win32api, win32gui as g, win32con as c
def handler(hwnd, msg, w, l):
    if msg == c.WM_COMMAND and w & 65535 == 103:
        g.SetWindowText(status, "已更新")
        return 0
    if msg == c.WM_DESTROY:
        g.PostQuitMessage(0)
        return 0
    return g.DefWindowProc(hwnd, msg, w, l)
cls = g.WNDCLASS()
cls.hInstance = h = win32api.GetModuleHandle(None)
cls.lpszClassName = "AttestaSampleForm"
cls.lpfnWndProc = handler
cls.hbrBackground = c.COLOR_WINDOW + 1
g.RegisterClass(cls)
win = g.CreateWindowEx(0x08000000,cls.lpszClassName,"模拟城市查询",c.WS_OVERLAPPEDWINDOW,35,45,430,330,0,0,h,None)
def add(kind, text, y, num, style=0):
    return g.CreateWindow(kind,text,c.WS_CHILD|c.WS_VISIBLE|style,20,y,300,30,win,num,h,None)
add("Static","城市",10,100)
add("Edit","",45,101,c.WS_BORDER|c.WS_TABSTOP)
add("Edit","private-test",90,102,c.ES_PASSWORD|c.WS_BORDER)
add("Button","查询",135,103,c.WS_TABSTOP)
status=add("Static","待查询",180,104)
g.ShowWindow(win,c.SW_SHOWNOACTIVATE)
print(win,win32api.GetCurrentProcessId(),flush=True)
g.PumpMessages()
"""


def model(*actions):
    client = Mock(base_url="https://example.invalid", model="offline")
    client.chat_tools.side_effect = [{"tool_calls": [{"name": "desktop_step", "arguments": action}]}
                                     for action in actions]
    return client


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.ui = Mock(target=SimpleNamespace(title="演示"))
        self.button = desktop.Control((1,), "按钮", "查询", None)
        self.ui.snapshot.return_value = [self.button]
        self.stop = threading.Event()
        self.policy = permissions.Permissions()

    def execute(self, task="点击 查询", confirm=lambda _: True, client=None):
        return desktop.run(self.ui, task, self.policy, confirm, self.stop, client)

    def test_denial_readonly_and_cancel(self):
        self.policy.select("只读")
        self.assertIn("查询", self.execute("查看控件"))
        with self.assertRaises(desktop.DesktopError):
            self.execute()
        self.policy.select("高度自主")
        with self.assertRaises(desktop.DesktopError):
            self.execute(confirm=lambda _: False)
        with self.assertRaises(desktop.DesktopError):
            self.execute(confirm=lambda _: self.stop.set() or True)
        self.ui.apply.assert_not_called()

    def test_duplicate_changed_and_wrong_type_rejected(self):
        self.ui.snapshot.return_value = [self.button]*2
        with self.assertRaises(desktop.DesktopError):
            self.execute()
        self.ui.snapshot.side_effect = [[self.button], []]
        with self.assertRaises(desktop.DesktopError):
            self.execute()
        self.ui.snapshot.side_effect = None
        for action in (dict(action="click", index=True), dict(action="click", index=0),
                       dict(action="fill", index=1, value="X"), dict(action="shell", index=1)):
            with self.assertRaises(desktop.DesktopError):
                self.execute(client=model(action))
        self.ui.apply.assert_not_called()

    def test_remote_preview_before_call_and_no_edit_values(self):
        self.ui.snapshot.return_value = [desktop.Control((2,), "输入框", "位置", None, "私密文本")]
        client = model(dict(action="stop"))
        confirm = Mock(return_value=False)
        with self.assertRaises(desktop.DesktopError):
            self.execute("查城市", confirm, client)
        self.assertNotIn("私密文本", confirm.call_args.args[0])
        client.chat_tools.assert_not_called()
        self.execute("查城市", client=client)
        self.assertNotIn("私密文本", str(client.chat_tools.call_args))

    def test_change_during_confirmation_and_late_model_reply(self):
        edit = desktop.Control((2,), "输入框", "城市", None, "北京")
        other = desktop.Control((2,), "输入框", "城市", None, "上海")
        self.ui.snapshot.side_effect = [[edit], [other], [self.button]]
        with self.assertRaises(desktop.DesktopError):
            self.execute("填写 城市=福州")
        client = model()
        client.chat_tools.side_effect = lambda *_: self.stop.set() or {"tool_calls": []}
        with self.assertRaisesRegex(desktop.DesktopError, "已停止"):
            self.execute("查询城市", client=client)
        self.ui.apply.assert_not_called()

    def test_local_click_and_fill(self):
        edit = desktop.Control((2,), "输入框", "城市", None)
        filled = desktop.Control((2,), "输入框", "城市", None, "福州")
        text = desktop.Control((3,), "文字", "已更新", None)
        self.ui.snapshot.side_effect = [[edit], [edit], [filled], [self.button], [self.button], [text]]
        self.assertIn("已回读", self.execute("填写 城市=福州"))
        self.assertIn("已更新", self.execute("点击 查询"))
        self.assertEqual(self.ui.apply.call_count, 2)

    def test_chat_command(self):
        from tb_autofill import agent_ui, desktop_ui
        self.assertIsNone(agent_ui._desktop_command("你能操控电脑吗"))
        app = SimpleNamespace(agent_input=Mock(), agent_running=False, busy=False)
        app.agent_input.get.return_value = "操控电脑：查看控件"
        with patch.object(agent_ui, "_social_reply", return_value=None), patch.object(desktop_ui, "show", return_value=None) as show:
            agent_ui._send(app)
        show.assert_called_once_with(app, "查看控件")


@unittest.skipUnless(sys.platform == "win32", "Windows UI Automation")
class WindowsTests(unittest.TestCase):
    def setUp(self):
        proc = subprocess.Popen([sys.executable, "-c", FORM], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.wait, 5)
        import win32gui, win32con
        handle, pid = map(int, proc.stdout.readline().split())
        self.addCleanup(win32gui.PostMessage, handle, win32con.WM_CLOSE, 0, 0)
        self.target = desktop.window_info(handle)
        self.assertEqual(self.target.pid, pid)

    def test_real_controls_and_simulated_model(self):
        ui = desktop.WindowsUI(self.target)
        cancelled = threading.Event()
        items = ui.snapshot(cancelled)
        self.assertEqual([x.kind for x in items].count("输入框"), 1)
        self.assertNotIn("private-test", str(items))
        ids = {x.name: i for i, x in enumerate(items, 1)}
        self.assertNotIn("关闭", ids)
        client = model(dict(action="fill", index=ids["城市"], value="福州"),
                       dict(action="click", index=ids["查询"]), dict(action="stop"))
        confirm = Mock(return_value=True)
        result = desktop.run(ui, "填写福州后点查询", permissions.Permissions(), confirm, cancelled, client)
        self.assertIn("2 步", result)
        self.assertEqual(confirm.call_count, 5)
        final = ui.snapshot(cancelled)
        self.assertIn("福州", [x.value for x in final])
        self.assertIn("已更新", [x.name for x in final])
        self.assertNotIn("private-test", str(client.chat_tools.call_args_list))
