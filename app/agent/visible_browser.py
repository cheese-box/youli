"""人工登录必须有可见窗口。旧的无头进程继续独立运行。"""

import json
import socket
from urllib.parse import quote, urlsplit

import httpx

from app.agent.browser import BrowserUnavailable
from scripts.start_browser import launch_browser


def version(endpoint):
    try:
        response = httpx.get(endpoint.rstrip("/") + "/json/version", timeout=2, trust_env=False)
        response.raise_for_status()
        info = response.json()
        if not isinstance(info, dict) or not info.get("webSocketDebuggerUrl"):
            return None
        return info
    except (httpx.HTTPError, ValueError):
        return None


def open_platform_tab(endpoint, url):
    """让可见浏览器先导航，再连接 Playwright，返回已创建的目标标识。"""
    response = httpx.put(
        endpoint.rstrip("/") + "/json/new?" + quote(url, safe=":/"), trust_env=False, timeout=10
    )
    response.raise_for_status()
    return response.json()["id"]


def headed(info):
    return info and "headless" not in (info.get("Browser", "") + info.get("User-Agent", "")).lower()


def interactive_endpoint(settings, directory):
    settings.validate_browser()
    url = settings.cdp_url.rstrip("/")
    u = urlsplit(url)
    if u.scheme not in {"http", "https"}:
        return url
    # 使用浏览器实例标识核对备用端口，防止复用后来占用端口的其他程序。
    record = directory / "interactive-browser.json"
    if record.exists():
        try:
            saved = json.loads(record.read_text(encoding="utf8"))
            if saved["source"] == url and 1024 <= saved["port"] <= 65535:
                endpoint = f"http://127.0.0.1:{saved['port']}"
                info = version(endpoint)
                if headed(info) and saved["id"] == info["webSocketDebuggerUrl"].split("/")[-1]:
                    return endpoint
        except (KeyError, ValueError, OSError, TypeError):
            pass
    current = version(url)
    if headed(current):
        return url
    if not current and u.hostname == "127.0.0.1" and u.scheme == "http" and u.port:
        try:
            return launch_browser(u.port, visible=True, profile=directory / "browser-profile")[1]
        except (RuntimeError, OSError):
            pass
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    _, endpoint, _ = launch_browser(port, visible=True, profile=directory / "interactive-profile")
    info = version(endpoint)
    if not headed(info):
        raise BrowserUnavailable("未能启动可见浏览器，尚未打开平台页面。")
    record.write_text(
        json.dumps(dict(source=url, port=port, id=info["webSocketDebuggerUrl"].split("/")[-1])),
        encoding="utf8",
    )
    return endpoint


def reveal(context, page):
    session = context.new_cdp_session(page)
    try:
        agent = session.send("Browser.getVersion")["userAgent"]
        if "headless" in agent.lower():
            raise BrowserUnavailable("当前是无头浏览器，无法显示登录窗口。请检查专用浏览器。")
        window = session.send("Browser.getWindowForTarget")
        if window["bounds"]["windowState"] == "minimized":
            session.send(
                "Browser.setWindowBounds",
                {"windowId": window["windowId"], "bounds": {"windowState": "normal"}},
            )
        page.bring_to_front()
        if not page.evaluate("document.visibilityState === 'visible'"):
            raise BrowserUnavailable("未能显示专用浏览器窗口，请检查桌面后重试。")
    finally:
        session.detach()
