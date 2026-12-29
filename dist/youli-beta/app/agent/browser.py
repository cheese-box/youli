import asyncio
import base64
import concurrent.futures
import json
import logging
import os
import secrets
import threading
from pathlib import Path
from urllib.parse import urlsplit

from app.agent.navigation import INSPECT, classify


class BrowserUnavailable(Exception):
    pass


class BrowserRejected(Exception):
    pass


class StaleView(BrowserRejected):
    pass


class BrowserEffectUnknown(Exception):
    pass


class BrowserUseAdapter:
    """提供页面观察、受限导航和已审核消息发送，不向模型暴露任意脚本/选择器/Agent.run。"""

    def __init__(self, settings, runtime_dir=None):
        self.settings = settings
        self.runtime_dir = Path(
            runtime_dir or Path(__file__).resolve().parents[2] / "data" / "browser-use"
        )
        self.loop = None
        self.thread = None
        self.browser = None
        self.pages = {}
        self.tabs = {}
        self.views = {}
        self.observed_text = {}
        self.lock = threading.Lock()

    def _call(self, coroutine, effect=False):
        with self.lock:
            if self.loop is None:
                self.loop = asyncio.new_event_loop()
                self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
                self.thread.start()
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return future.result(timeout=35)
        except concurrent.futures.TimeoutError:
            future.cancel()
            if effect:
                raise BrowserEffectUnknown(
                    "操作超时，结果不确定，请核实页面，不能自动重试"
                ) from None
            raise BrowserUnavailable("浏览器操作超时，请检查本机 CDP 连接") from None

    async def _page(self, conversation_id):
        if self.browser is None:
            try:
                self.settings.validate_browser()
                # 此进程处理案件内容，关闭浏览器库的遥测与云端同步。
                self.runtime_dir.mkdir(parents=True, exist_ok=True)
                os.environ["BROWSER_USE_CONFIG_DIR"] = str(self.runtime_dir.resolve())
                os.environ["ANONYMIZED_TELEMETRY"] = "false"
                os.environ["BROWSER_USE_CLOUD_SYNC"] = "false"
                os.environ["BROWSER_USE_LOGGING_LEVEL"] = "error"
                from browser_use import Browser

                logging.getLogger("browser_use").setLevel(logging.ERROR)
                browser = Browser(
                    cdp_url=self.settings.cdp_url,
                    keep_alive=True,
                    enable_default_extensions=False,
                    captcha_solver=False,
                    accept_downloads=False,
                    viewport={"width": 1600, "height": 1000},
                    allowed_domains=[urlsplit(self.settings.target_url).hostname],
                )
                await asyncio.wait_for(browser.start(), timeout=20)
                self.browser = browser
            except Exception:
                raise BrowserUnavailable(
                    "无法连接浏览器。请运行 python -m scripts.start_browser，并检查 CDP 配置"
                ) from None
        if conversation_id not in self.pages:
            try:
                page = await asyncio.wait_for(
                    self.browser.new_page(self.settings.target_url), timeout=15
                )
                await page.set_viewport_size(1600, 1000)
                for _ in range(40):
                    ready = json.loads(
                        await page.evaluate("() => ({url:location.href,state:document.readyState})")
                    )
                    if ready["url"] != "about:blank" and ready["state"] != "loading":
                        break
                    await asyncio.sleep(0.1)
                self.pages[conversation_id] = page
            except Exception:
                raise BrowserUnavailable("无法打开已配置的目标页面，请检查浏览器及地址") from None
        return self.pages[conversation_id]

    async def _inspect(self, page, **options):
        cfg = dict(
            urls=self.settings.approved_urls(),
            nav=self.settings.navigation_selector,
            search=self.settings.search_selector,
            input=self.settings.input_selector,
            send=self.settings.send_selector,
            **options,
        )
        try:
            result = json.loads(await page.evaluate(INSPECT, json.dumps(cfg, ensure_ascii=False)))
        except Exception:
            if options:
                raise BrowserEffectUnknown("操作状态未知，请核实页面后继续") from None
            raise BrowserUnavailable("读取页面失败，请检查页面及选择器配置") from None
        if result.get("stale"):
            raise StaleView("控件或页面已更新，未执行操作。重新观察并调整方案。")
        if result.get("changed") and not result.get("ok"):
            raise BrowserEffectUnknown("操作后页面离开了授权范围，请人工核实")
        if not result.get("ok"):
            raise BrowserRejected("页面或控件已变化，请重新核实授权地址与页面")
        return result

    async def _observe(self, conversation_id):
        self.views.pop(conversation_id, None)
        self.observed_text.pop(conversation_id, None)
        page = await self._page(conversation_id)
        view = await self._inspect(page)
        tabs = self.tabs.setdefault(conversation_id, {"t1": page})
        token = secrets.token_hex(8)
        if not view["requires_human"]:
            self.views[conversation_id] = (token, page, view)
            self.observed_text[conversation_id] = view["text"]
        kind = classify(view)
        return {
            **view,
            "snapshot": token,
            "page_type": kind,
            "tabs": list(tabs),
            "active_tab": next(k for k, v in tabs.items() if v is page),
            "summary": f"已读取{kind}，可操作控件 {len(view['elements'])} 个",
        }

    def action(self, conversation_id, args, guard):
        return self._call(self._action(conversation_id, args, guard), effect=True)

    async def _action(self, cid, args, guard):
        cached = self.views.pop(cid, None)
        self.observed_text.pop(cid, None)
        if not cached or cached[0] != args["snapshot"] or cached[1] is not self.pages.get(cid):
            raise BrowserRejected("页面快照已失效")
        _, page, before = cached
        tabs = self.tabs[cid]
        op = args["operation"]
        with guard():
            await self._inspect(page, action=args, before=before)
            if op == "new_tab":
                if len(tabs) >= 3:
                    raise BrowserRejected("每个会话最多三个标签页")
                try:
                    new = await asyncio.wait_for(
                        self.browser.new_page(self.settings.target_url), 15
                    )
                except Exception:
                    raise BrowserEffectUnknown("新标签页状态未知") from None
                tabs[f"t{len(tabs) + 1}"] = new
                self.pages[cid] = new
            if op == "switch_tab":
                dest = tabs.get(args["ref"])
                if not dest or (await self._inspect(dest))["requires_human"]:
                    raise BrowserRejected("标签不可用或需人工接管")
                self.pages[cid] = dest
        label = next(
            (e["label"] for e in before["elements"] if e["ref"] == args["ref"]), args["ref"]
        )
        return dict(ok=True, summary=f"{op} {label}，请重新观察页面")

    def screenshot(self, cid, snapshot):
        return self._call(self._screenshot(cid, snapshot))

    async def _screenshot(self, cid, snapshot):
        cached = self.views.get(cid)
        if not cached or cached[0] != snapshot:
            raise BrowserRejected("截图快照已失效")
        _, page, view = cached
        if await self._inspect(page) != view:
            raise BrowserRejected("取证前页面变化")
        try:
            image = base64.b64decode(await page.screenshot(format="png"), validate=True)
            if not image.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError
        except Exception:
            raise BrowserUnavailable("无法生成页面截图") from None
        if await self._inspect(page) != view:
            raise BrowserRejected("取证时页面变化，截图已丢弃")
        return image

    def observe(self, conversation_id):
        return self._call(self._observe(conversation_id))

    async def _send(self, conversation_id, text, guard):
        cached = self.views.pop(conversation_id, None)
        page = self.pages.get(conversation_id)
        if not cached or cached[1] is not page:
            raise BrowserRejected("页面已失效，请重新确认")
        observed = self.observed_text.pop(conversation_id, None)
        if page is None or observed is None:
            raise BrowserRejected("原会话页面已断开，请重新观察页面并确认消息")
        script = """(target, inputSelector, sendSelector, message, observed) => {
            const wanted = new URL(target);
            const needsHuman = () => !!document.querySelector(
                'input[type="password"], [data-youli-human-required="true"]'
            );
            if (location.href !== wanted.href)
                return {ok:false, error:"页面离开了已授权地址"};
            if (needsHuman() || (document.body?.innerText || "").slice(-12000) !== observed)
                return {ok:false,error:"页面内容已变化或需要人工接管，请重新核实"};
            const input=document.querySelector(inputSelector);
            const button=document.querySelector(sendSelector);
            if (!input || !button || !input.getClientRects().length ||
                !button.getClientRects().length || input.disabled || button.disabled)
                return {ok:false, error:"已配置的消息输入框或发送按钮不可用"};
            if (input.matches('input[type="password"],input[type="hidden"],input[type="file"]'))
                return {ok:false, error:"输入框类型不允许用于协商消息"};
            if (input instanceof HTMLTextAreaElement || input instanceof HTMLInputElement) {
                const proto=input instanceof HTMLTextAreaElement ?
                    HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
                Object.getOwnPropertyDescriptor(proto,"value").set.call(input,message);
            } else if (input.isContentEditable) {
                input.textContent=message;
            } else return {ok:false,error:"不支持此消息输入控件"};
            input.dispatchEvent(new Event("input",{bubbles:true}));
            input.dispatchEvent(new Event("change",{bubbles:true}));
            const actual = input.isContentEditable ? input.textContent : input.value;
            if (actual !== message || location.href !== wanted.href || needsHuman() ||
                input !== document.querySelector(inputSelector) || input.disabled ||
                button !== document.querySelector(sendSelector) || button.disabled ||
                !button.getClientRects().length)
                return {ok:false,error:"消息或控件发生变化，未点击发送，请检查页面草稿"};
            button.click();
            return {ok:true,summary:"已在浏览器点击发送；仍需观察页面确认处理结果"};
        }"""
        try:
            with guard():
                result = json.loads(
                    await page.evaluate(
                        script,
                        cached[2]["url"],
                        self.settings.input_selector,
                        self.settings.send_selector,
                        text,
                        observed,
                    )
                )
                if not result.get("ok"):
                    raise BrowserRejected(result.get("error", "发送前页面校验失败"))
        except BrowserRejected:
            raise
        except Exception as error:
            # 业务权限错误明确表示尚未点击；CDP 传输错误可能发生在点击之后。
            from app.agent.repository import RunStopped
            from app.storage import DomainError

            if isinstance(error, (RunStopped, DomainError)):
                raise
            raise BrowserEffectUnknown("发送调用中断，结果不确定；请人工核实页面后再继续") from None
        return result

    def send(self, conversation_id, text, guard):
        return self._call(self._send(conversation_id, text, guard), effect=True)

    async def _close(self):
        if self.browser is not None:
            await self.browser.stop()
            self.browser = None

    def close(self):
        if self.loop is None:
            return
        try:
            future = asyncio.run_coroutine_threadsafe(self._close(), self.loop)
            future.result(timeout=8)
        except Exception:
            pass
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=2)
            self.loop = None
