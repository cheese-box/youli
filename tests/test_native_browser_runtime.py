from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app.agent.platforms import PLATFORMS
from app.main import create_app
from tests.test_m1 import SETTINGS, ScriptedModel, approve, begin, plan, settle


class PausingExecutor:
    def __init__(self):
        self.calls = []
        self.logins = {}

    def execute(self, cid, run, grant, context, previous, check, report):
        assert check() == grant
        self.calls.append((run, grant, previous, context["latest_user_message"]))
        report(1, "click", False)
        return {
            "outcome": "needs_user" if len(self.calls) == 1 else "completed",
            "summary": "请补充订单月份" if len(self.calls) == 1 else "已找到订单",
            "tab": "case-tab",
            "ok": len(self.calls) == 2,
        }

    def close(self):
        pass


@pytest.mark.parametrize("platform", ["jd", "taobao", "fixed"])
def test_all_entrances_delegate_and_resume_the_approved_task(tmp_path, platform):
    fixed = platform == "fixed"
    target = SETTINGS.target_url if fixed else PLATFORMS[platform].orders
    name = "本店" if fixed else PLATFORMS[platform].name
    model = ScriptedModel([plan(target_url=target)])
    executor = PausingExecutor()
    with TestClient(
        create_app(
            tmp_path,
            agent_settings=replace(SETTINGS, auto_platform=not fixed),
            agent_model=model,
            agent_browser=executor,
        )
    ) as client:
        pending = begin(client, f"帮我在{name}查鼠标订单")
        assert pending["pending"]["proposal"]["access"] == "browser_use"
        assert not executor.calls
        paused = approve(client, pending)
        assert paused["messages"][-1]["content"] == "请补充订单月份"
        response = client.post(
            f"/api/agent/conversations/{paused['id']}/messages", json={"message": "去年三月"}
        )
        assert response.status_code == 202
        finished = settle(client, paused["id"])
        assert finished["receipts"][-1]["result"]["outcome"] == "completed"
        first, resumed = executor.calls
        assert first[:2] == resumed[:2]
        assert resumed[2]["tab"] == "case-tab"
        assert resumed[3] == "去年三月"
        assert len(model.contexts) == 1
