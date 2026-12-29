"""真实浏览器在本地内存网页验证导航权限，无网络购物请求。"""

import asyncio
import json
from contextlib import nullcontext

from playwright.async_api import async_playwright

from app.agent.browser import BrowserRejected, BrowserUseAdapter
from app.agent.settings import Settings
from scripts.verify_m1_browser import find_browser

HTML = """<meta charset=utf-8><h2>我的订单</h2>
<input type=search placeholder="搜索商品"><input placeholder="昵称">
<button>查看洗衣机</button><button>支付</button><button>提交退款申请</button>
<button data-youli-send>发送</button><div style="height:2400px"></div>"""


class Page:
    def __init__(self, tab):
        self.tab = tab

    async def evaluate(self, script, arg):
        return json.dumps(await self.tab.evaluate(script, arg), ensure_ascii=False)


class Browser:
    def __init__(self, context):
        self.context = context

    async def new_page(self, url):
        tab = await self.context.new_page()
        await tab.goto(url)
        return Page(tab)


async def run():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=find_browser(), headless=True)
        context = await browser.new_context()
        await context.route(
            "**/*", lambda route: route.fulfill(content_type="text/html", body=HTML)
        )
        settings = Settings(
            target_url="http://127.0.0.1/shop",
            navigation_selector="button",
            search_selector="input",
        )
        adapter = BrowserUseAdapter(settings)
        adapter.browser = Browser(context)
        adapter.pages["c"] = await adapter.browser.new_page(settings.target_url)
        tab = adapter.pages["c"].tab

        async def step(view, op, ref="", text=""):
            return await adapter._action(
                "c", dict(operation=op, ref=ref, text=text, snapshot=view["snapshot"]), nullcontext
            )

        async def reject(view, op, ref):
            try:
                await step(view, op, ref)
            except BrowserRejected:
                return
            raise AssertionError("应拒绝操作")

        v = await adapter._observe("c")
        assert [e["label"] for e in v["elements"]] == ["搜索商品", "查看洗衣机"]
        await step(v, "fill", "e0", "洗衣机")
        assert await tab.locator("input").first.input_value() == "洗衣机"
        await reject(v, "click", "e1")
        await reject(await adapter._observe("c"), "click", "e2")
        v = await adapter._observe("c")
        await tab.locator("h2").evaluate("n=>n.innerText='订单变动'")
        await reject(v, "click", "e1")
        await step(await adapter._observe("c"), "scroll_down")
        assert (await adapter._observe("c"))["scroll"][1] > 0
        await step(await adapter._observe("c"), "scroll_up")
        await step(await adapter._observe("c"), "new_tab")
        v = await adapter._observe("c")
        assert v["active_tab"] == "t2"
        await step(v, "switch_tab", "t1")
        assert (await adapter._observe("c"))["active_tab"] == "t1"
        await browser.close()
        print("M3 browser checks passed")


if __name__ == "__main__":
    asyncio.run(run())
