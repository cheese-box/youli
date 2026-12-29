"""仅用于浏览器协议验收的测试模型，生产入口不会导入本模块。"""

import os

from app.agent.contracts import parse_decision
from app.agent.settings import Settings
from app.main import create_app
from simulation.protocol_runtime import InjectedBrowserRuntime


class ProtocolFixture:
    def decide(self, context):
        def choose(action, **arguments):
            return parse_decision(
                {
                    "action": action,
                    "arguments": arguments,
                    "notice": "协议测试模型选择：" + action,
                }
            )

        history = context["history"]
        tools = [item["data"] for item in history if item["kind"] == "tool_result"]
        if "goal" not in context["case"]:
            return choose("update_case", facts={"goal": "退货退款"})
        if not any(item["tool"] == "search_knowledge" for item in tools):
            return choose("search_knowledge", query="手机质量问题退款")
        if not context["current_plan"]:
            return choose(
                "propose_plan",
                summary="基于实际页面反馈核实手机质量争议，申请退货退款",
                goal="退货退款",
                target_url=context["browser_target"],
                shared_facts=["description", "goal"],
                message_limit=2,
                ttl_seconds=3600,
            )
        observed = [item["result"] for item in tools if item["tool"] == "observe_browser"]
        sent = [item for item in tools if item["tool"] == "send_message"]
        if not observed or (tools and tools[-1]["tool"] == "send_message"):
            return choose("observe_browser")
        if sent:
            return choose(
                "finish", summary="已发送协商内容并读取回复；商家登记了质量问题，尚未退款。"
            )
        text = observed[-1].get("text", "")
        if "请提供订单号" in text:
            return choose(
                "ask_user", question="商家要求核对订单号。请补充订单号，我不会编造该信息。"
            )
        if "不再提出任何投诉" in text:
            return choose(
                "ask_user",
                question="商家提出部分退款及不再投诉条件。你是否接受？在你确认前不会答应。",
            )
        return choose(
            "send_message", text="手机存在屏幕质量问题，请核实故障并提供退货退款处理方案。"
        )

    def close(self):
        pass


scenario = os.environ.get("YOULI_SMOKE_SCENARIO", "refusal")
settings = Settings(
    model_name="protocol-fixture-not-live-ai",
    api_key="test-only",
    cdp_url="http://127.0.0.1:9233",
    target_url="http://127.0.0.1:8766/demo/merchant?scenario=" + scenario,
)
app = create_app(
    agent_runtime=InjectedBrowserRuntime, agent_settings=settings, agent_model=ProtocolFixture()
)
