"""受限浏览器任务和明确指定的 Windows 窗口操作。"""
import ipaddress
import json
from urllib.parse import quote, urlsplit


def public_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.port not in (None, 443) or "." not in host or
            parts.username is not None or parts.password is not None or
            host.endswith((".local", ".internal", ".localhost")) or "\\" in url):
        raise ValueError("只允许公开 HTTPS 网页。")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("请提供网站域名。")


def fill(page, values):
    if not isinstance(values, dict) or len(values) > 12:
        raise ValueError("表单最多 12 项。")
    for label,value in values.items():
        field = page.get_by_label(label, exact=True)
        if field.count() != 1 or not field.is_editable() or not field.evaluate(
                """e => e.tagName === 'TEXTAREA' || e.tagName === 'INPUT' &&
                   ['text','email','search','tel'].includes(e.type)"""):
            raise ValueError("表单项不可填写或名称不唯一。")
        field.fill(str(value), timeout=3000)


def web(action, name, data, policy, confirm):
    from playwright.sync_api import sync_playwright
    url = "https://www.bing.com/search?q=" + quote(name, safe="") if action == "search" else name
    host = public_url(url)
    if data and policy.mode == "只读":
        raise PermissionError
    if not policy.allow("remote", f"使用独立 Edge 窗口读取网页\n{url}\n"
                        f"表单内容可能被网站直接读取，不自动提交。\n{data}", confirm):
        raise PermissionError
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=not bool(data))
        try:
            page = browser.new_page(accept_downloads=False, service_workers="block")
            page.set_default_timeout(10000)
            def route(request):
                req = request.request
                parts = urlsplit(req.url)
                if (parts.scheme == "https" and parts.hostname == host and parts.port in (None, 443)
                        and req.method == "GET" and req.resource_type in ("document", "stylesheet")):
                    request.continue_()
                else:
                    request.abort()
            page.route("**/*", route)
            page.goto(url, wait_until="domcontentloaded", timeout=18000)
            if data:
                fill(page, json.loads(data))
                confirm("已填入，请查看独立浏览器窗口。关闭此提示将结束预览，不会自动提交。")
            links = page.get_by_role("link").evaluate_all(
                "nodes => nodes.slice(0,12).map(n=>n.innerText+' '+n.href).join('\\n')")
            return page.url + "\n" + links[:1800] + "\n" + page.locator("body").inner_text()[:3600]
        finally:
            browser.close()


def window(title, operation, policy, confirm):
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user.FindWindowW.restype = wintypes.HWND
    user.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    commands = {"maximize": 3, "restore": 9, "minimize": 6}
    if not title or operation not in commands:
        raise ValueError("需完整窗口标题与窗口操作。")
    handle = user.FindWindowW(None, title)
    if not handle or not policy.allow("desktop", f"调整窗口 {title} · {operation}", confirm):
        raise PermissionError
    if handle != user.FindWindowW(None, title):
        raise ValueError("目标窗口已变化。")
    if not user.ShowWindowAsync(handle, commands[operation]):
        raise OSError("未能调整目标窗口。")
    return "已请求调整指定窗口。"
