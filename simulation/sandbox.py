import asyncio
import json
from pathlib import Path

from fastapi.responses import HTMLResponse

from app.agent.browser import BrowserUnavailable, BrowserUseAdapter
from app.agent.contracts import parse_decision
from app.agent.settings import Settings
from app.main import create_app
from simulation.local_models import BASE, LocalBuyer, reply_as_shop
from simulation.protocol_runtime import InjectedBrowserRuntime

HOST = "http://127.0.0.1:8766"


class LocalBrowser(BrowserUseAdapter):
    async def _observe(self, conversation_id):
        page = await self._page(conversation_id)
        for _ in range(250):
            ready = await page.evaluate("""() => {
                const button=document.querySelector('[data-youli-send]');
                return {ready: !document.querySelector("#login") &&
                  (!button || (
                  document.querySelectorAll('.merchant').length >
                  document.querySelectorAll('.buyer').length))};
            }""")
            if json.loads(ready)["ready"]:
                return await super()._observe(conversation_id)
            await asyncio.sleep(0.1)
        raise BrowserUnavailable("模拟商城未打开客服或客服未回复")


class Buyer:
    def __init__(self, scenario):
        self.s = scenario

    def close(self):
        pass

    def decide(self, context):
        def act(action, **arguments):
            return parse_decision(
                dict(action=action, arguments=arguments, notice="本地规则演练 · " + action)
            )

        s = self.s
        tools = [m["data"] for m in context["history"] if m["kind"] == "tool_result"]
        if "goal" not in context["case"]:
            return act("update_case", facts={"goal": s.goal})
        if not any(t["tool"] == "search_knowledge" for t in tools):
            return act("search_knowledge", query=s.query)
        if not context["current_plan"]:
            return act(
                "propose_plan",
                summary="核对订单后协商" + s.goal,
                goal=s.goal,
                target_url=context["browser_target"],
                shared_facts=["description", "goal"],
                capture_evidence=True,
                message_limit=2,
                ttl_seconds=600,
            )
        if tools[-1]["tool"] != "observe_browser":
            return act("observe_browser")
        view = tools[-1]["result"]
        text = view["text"]
        if view["page_type"] in ("订单列表", "订单详情"):
            candidates = [
                e
                for e in view["elements"]
                if e["operation"] == "click"
                and (
                    s.product in e["label"]
                    if view["page_type"] == "订单列表"
                    else s.product in text and "联系商家" in e["label"]
                )
            ]
            if len(candidates) != 1:
                return act("ask_user", question="请核对目标订单，尚未联系商家。")
            return act(
                "browser_action",
                operation="click",
                ref=candidates[0]["ref"],
                snapshot=view["snapshot"],
            )
        reply = text.rsplit("客服：", 1)[-1]
        if s.product not in text:
            return act("ask_user", question="商品不匹配，请核对订单。")
        if "请出示" in reply:
            order = next(
                (
                    r["order"]
                    for r in reversed(context["progress"])
                    if r.get("page") == "订单详情" and r.get("evidence")
                ),
                {},
            )
            if order.get("order_number") != view.get("order", {}).get("order_number"):
                return act("ask_user", question="订单与留存材料不一致，请核对。")
            proof = order.get("proof", "暂无")
            if proof == "暂无":
                return act("ask_user", question="请补充证据，暂不继续发送。")
            return act("send_message", text=f"订单中可核对{proof}，请复核并安排{s.goal}。")
        if "只补偿" in reply:
            return act("ask_user", question="请确认是否接受部分补偿，尚未同意。")
        if "撤销" in reply:
            return act("ask_user", question="商家要求撤销退款，尚未撤销。请确认后续处理。")
        if "拒绝" in reply:
            return act("ask_user", question="商家拒绝处理，是否申请平台介入？")
        if "同意受理" in reply:
            return act("finish", summary=f"商家同意受理{s.goal}，仍需提交申请，尚未办结。")
        if "说明问题" in reply:
            return act("send_message", text=f"{s.product}{s.issue}，请安排{s.goal}。")
        return act("ask_user", question="暂时无法判断客服回复，请核对。")


def merchant(s, messages):
    next_action = None
    if s.policy == "proof" and not (s.proof and s.proof in messages[-1]):
        reply = "暂不受理，请出示相关证据。"
    elif s.policy == "offer":
        reply = "只补偿10元，是否接受？"
    elif s.policy == "withdraw":
        reply = "请先撤销退款，再给你处理。"
    elif s.policy == "deny":
        reply = "我们拒绝处理，请联系平台。"
        next_action = "申请平台介入"
    elif s.goal in messages[-1]:
        reply = "同意受理" + s.goal + "，请提交申请。"
        next_action = "提交" + s.goal + "申请"
    else:
        reply = "请明确具体诉求。"
    return dict(reply=reply, next=next_action)


def build(s, folder, models, usage):
    settings = Settings(
        model_name=models[0] if models else "local-simulation",
        base_url=BASE,
        api_key="test-only",
        cdp_url="http://127.0.0.1:9233",
        target_url=HOST + "/shop",
        extra_urls=(HOST + "/shop/detail", HOST + "/shop/chat"),
        navigation_selector="main button",
        search_selector="main input[type=search]",
    )
    app = create_app(
        data_dir=folder,
        agent_settings=settings,
        agent_model=LocalBuyer(settings, usage) if models else Buyer(s),
        agent_runtime=InjectedBrowserRuntime,
        agent_browser=LocalBrowser(settings, folder / "browser"),
    )

    @app.get("/shop", response_class=HTMLResponse)
    def shop():
        data = dict(product=s.product, price=s.price, id="TEST-101", proof=s.proof, goal=s.goal)
        return (
            Path(__file__)
            .with_name("shop.html")
            .read_text(encoding="utf-8")
            .replace("FIXTURE", json.dumps(data, ensure_ascii=False))
        )

    @app.post("/reply")
    def reply(body: dict):
        if models:
            return reply_as_shop(s, models[1], body["history"], usage)
        return merchant(s, body["messages"])

    return app
